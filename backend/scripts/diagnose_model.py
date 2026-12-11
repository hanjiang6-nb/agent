"""模型网关只读诊断；不输出密钥、请求头或配置文件。"""
import asyncio
import json
import os
import time
from pathlib import Path

import httpx


async def probe(label, *, model=None, stream=False):
    started = time.monotonic()
    stages = []

    async def trace(event, info):
        if event.endswith('.complete') or event.endswith('.failed'):
            stages.append({'event': event, 'seconds': round(time.monotonic() - started, 3)})

    item = {'probe': label, 'model': model, 'stream': stream}
    base = os.environ['LLM_BASE_URL'].rstrip('/')
    headers = {'Authorization': 'Bearer ' + os.environ['LLM_API_KEY']}
    try:
        async with asyncio.timeout(45):
            async with httpx.AsyncClient(proxy=os.getenv('LLM_PROXY') or None,
                                         trust_env=False, timeout=httpx.Timeout(40, connect=10)) as client:
                if model is None:
                    r = await client.get(base + '/models', headers=headers, extensions={'trace': trace})
                    item['http_status'] = r.status_code
                    if r.is_success:
                        item['qwen_models'] = [m['id'] for m in r.json().get('data', []) if 'qwen' in m['id'].lower()]
                else:
                    body = {'model': model, 'messages': [{'role': 'user', 'content': '只回复：连接正常'}],
                            'stream': stream, 'enable_thinking': False, 'max_tokens': 20}
                    async with client.stream('POST', base + '/chat/completions', headers=headers,
                                             json=body, extensions={'trace': trace}) as r:
                        item['http_status'] = r.status_code
                        if stream and r.is_success:
                            async for line in r.aiter_lines():
                                if line.startswith('data:'):
                                    item['first_data_seconds'] = round(time.monotonic() - started, 3)
                                    # Only return content generated for this harmless diagnostic prompt.
                                    if line[5:].strip() != '[DONE]':
                                        data = json.loads(line[5:])
                                        item['first_content'] = data.get('choices', [{}])[0].get('delta', {}).get('content')
                                    break
                        else:
                            await r.aread()
                            if r.is_success:
                                item['answer'] = r.json()['choices'][0]['message'].get('content')
                            else:
                                # Avoid logging arbitrary upstream error bodies.
                                item['error_body_bytes'] = len(r.content)
    except Exception as exc:
        item['exception_type'] = type(exc).__name__
    item['seconds'] = round(time.monotonic() - started, 3)
    item['network_stages'] = stages
    print(json.dumps(item, ensure_ascii=False), flush=True)
    return item


async def main():
    results = await asyncio.gather(
        probe('models'),
        probe('current_nonstream', model=os.environ['LLM_MODEL']),
        probe('current_stream', model=os.environ['LLM_MODEL'], stream=True),
        probe('invalid_model_control', model='checkpoint-diagnostic-nonexistent-model'),
    )
    Path('/tmp/model-diagnostics.json').write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    asyncio.run(main())
