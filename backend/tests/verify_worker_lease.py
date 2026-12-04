"""已部署 API/Worker 的真实模型与租约故障注入验收；不使用 mock。"""
import json
import time
from datetime import timedelta
from pathlib import Path
from uuid import UUID

import httpx
from sqlalchemy import func, update

from app.db.session import SessionLocal
from app.models.run import Run


REPORT = Path('/tmp/worker-lease-verification.json')
report = {'checks': [], 'normal_samples': []}


def check(name, passed):
    report['checks'].append({'case': name, 'passed': bool(passed)})
    print(f'{name}: {bool(passed)}', flush=True)
    if not passed:
        raise AssertionError(name)


def row(run_id):
    with SessionLocal() as session:
        return session.get(Run, UUID(run_id)).to_dict(include_execution=True)


def submit(client, title):
    response = client.post('/api/v1/runs', json={
        'title': title,
        'goal': '请严格按顺序使用计算工具，后一轮根据上一轮工具结果计算：'
                '先计算128乘37，再减去200，再除以2，最后加100。'
                '每轮只调用一次工具，四次计算完成后给出最终金额。'
                '最终回复请写900到1100字的中文采购预算说明，包含费用构成、'
                '两人分摊、追加费用、采购预算管理建议。先给金额，再写完整说明。',
    })
    check(title + '_created_201', response.status_code == 201)
    return response.json()


def main():
    with httpx.Client(base_url='http://127.0.0.1:8000', timeout=10) as client:
        for endpoint in ('/healthz', '/readyz'):
            check(endpoint, client.get(endpoint).status_code == 200)

        task = submit(client, '租约与心跳正常执行验收')
        report['normal_created'] = task
        deadline = time.monotonic() + 240
        previous = None
        while time.monotonic() < deadline:
            response = client.get('/api/v1/runs/' + task['id'])
            response.raise_for_status()
            current = response.json()
            saved = row(task['id'])
            key = (saved['status'], saved['heartbeat_at'])
            if key != previous:
                sample = {k: saved[k] for k in (
                    'status', 'worker_id', 'execution_version',
                    'heartbeat_at', 'lease_expires_at',
                )}
                report['normal_samples'].append(sample)
                print(json.dumps(sample, default=str), flush=True)
                previous = key
            if current['status'] in ('succeeded', 'failed', 'needs_attention'):
                break
            time.sleep(0.5)
        report['normal_api'] = current
        report['normal_database'] = saved
        check('normal_succeeded', current['status'] == 'succeeded')
        beats = {x['heartbeat_at'] for x in report['normal_samples'] if x['heartbeat_at']}
        check('heartbeat_advanced', len(beats) >= 2)
        check('lease_cleared', saved['lease_expires_at'] is None)
        check('api_equals_database', saved['result'] == current['result'] and saved['status'] == current['status'])
        values = [x['result'].get('result') for x in current['result']['tool_trace'] if x['name'] == 'calculate']
        check('real_tool_results', values == [4736.0, 4536.0, 2268.0, 2368.0])

        task = submit(client, '租约过期故障注入验收')
        report['fault_created'] = task
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            saved = row(task['id'])
            if saved['status'] == 'running':
                break
            time.sleep(0.2)
        check('fault_task_claimed', saved['status'] == 'running')
        with SessionLocal.begin() as session:
            changed = session.execute(update(Run).where(
                Run.id == UUID(task['id']), Run.status == 'running',
                Run.worker_id == saved['worker_id'],
                Run.execution_version == saved['execution_version'],
            ).values(lease_expires_at=func.clock_timestamp() - timedelta(seconds=1)).returning(Run.id)).scalar_one_or_none()
        check('fault_injected', changed is not None)
        report['fault_after_injection'] = row(task['id'])
        print('Waiting for the real Worker heartbeat to reject the expired lease...', flush=True)
        time.sleep(22)
        current = client.get('/api/v1/runs/' + task['id']).json()
        saved = row(task['id'])
        report['fault_api_before_cleanup'] = current
        report['fault_database_before_cleanup'] = saved
        check('expired_task_not_submitted', current['status'] == 'running' and current['result'] is None and saved['finished_at'] is None)
        check('expired_task_not_renewed', saved['heartbeat_at'] == report['fault_after_injection']['heartbeat_at'])

        # 仅处理本脚本创建且已过期的故障注入任务，明确标记为人工结案，非自动恢复。
        with SessionLocal.begin() as session:
            changed = session.execute(update(Run).where(
                Run.id == UUID(task['id']), Run.status == 'running',
                Run.worker_id == saved['worker_id'],
                Run.execution_version == saved['execution_version'],
                Run.lease_expires_at < func.clock_timestamp(),
            ).values(
                status='needs_attention',
                error='故障注入验收结束：测试程序人工标记待处理，未自动重试任务。',
                execution_version=Run.execution_version + 1,
                lease_expires_at=None,
                finished_at=func.clock_timestamp(), updated_at=func.clock_timestamp(),
            ).returning(Run.id)).scalar_one_or_none()
        check('test_only_manual_cleanup', changed is not None)
        report['fault_manual_cleanup'] = row(task['id'])


if __name__ == '__main__':
    try:
        main()
    finally:
        report['passed'] = bool(report['checks']) and all(x['passed'] for x in report['checks'])
        REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
        print('Report: ' + str(REPORT), flush=True)
