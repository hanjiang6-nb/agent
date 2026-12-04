/** Same-origin cookie authentication. No token or business data in localStorage. */
export class ApiError extends Error {
  constructor(message, {status = 0, code = 'NETWORK_ERROR', requestId = '', uncertain = false} = {}) {
    super(message); Object.assign(this, {status, code, requestId, uncertain});
  }
}

export async function request(path, {method = 'GET', body, signal, idempotencyKey} = {}) {
  const controller = new AbortController();
  const onAbort = () => controller.abort(signal?.reason);
  if (signal?.aborted) onAbort();
  signal?.addEventListener('abort', onAbort, {once: true});
  const writing = method !== 'GET';
  const timer = setTimeout(() => controller.abort(), writing ? 30000 : 12000);
  try {
    const response = await fetch(`/api/v1${path}`, {
      method, signal: controller.signal, credentials: 'same-origin',
      headers: {Accept: 'application/json', ...(body ? {'Content-Type': 'application/json'} : {}), ...(idempotencyKey ? {'Idempotency-Key': idempotencyKey} : {})},
      ...(body ? {body: JSON.stringify(body)} : {})
    });
    const data = await response.json().catch(() => null);
    if (!response.ok) {
      if (response.status === 401 && !path.startsWith('/auth/') && typeof window !== 'undefined') window.dispatchEvent(new Event('session-expired'));
      const messages = {401: '登录状态失效，请在后端完成登录后重试。', 403: '当前账号没有执行此操作的权限。', 409: '数据状态已变化，请刷新后重新确认。', 422: '提交内容未通过校验，请检查输入。', 429: '请求过于频繁，请稍后重试。', 502: '暂时无法连接后端服务。', 503: '后端服务尚未连接或暂时不可用。', 504: '后端响应超时，请稍后查看任务状态。'};
      const explicitlyUnimplemented = response.status === 501 && data?.error?.code === 'NOT_IMPLEMENTED';
      throw new ApiError(data?.error?.message || messages[response.status] || `请求失败（${response.status}）`, {status: response.status, code: data?.error?.code || 'HTTP_ERROR', requestId: data?.error?.request_id || response.headers.get('X-Request-ID') || '', uncertain: writing && response.status >= 500 && !explicitlyUnimplemented});
    }
    if (!data || typeof data !== 'object') throw new ApiError('接口未返回有效的 JSON 数据，请核对接口契约。', {code: 'INVALID_RESPONSE', uncertain: writing});
    return data;
  } catch (error) {
    if (signal?.aborted) throw new DOMException('页面请求已取消', 'AbortError');
    if (error instanceof ApiError) throw error;
    throw new ApiError(controller.signal.aborted ? '请求超时，请检查服务连接。' : '网络连接失败，请检查后端服务。', {uncertain: writing});
  } finally {
    clearTimeout(timer); signal?.removeEventListener('abort', onAbort);
  }
}

const id = value => encodeURIComponent(value);
const query = params => {const q = new URLSearchParams(); for (const [k,v] of Object.entries(params || {})) if (v !== '' && v !== undefined) q.set(k, v); return q.size ? `?${q}` : '';};
export const api = {
  me: () => request('/auth/me'),
  register: body => request('/auth/register', {method: 'POST', body}),
  login: body => request('/auth/login', {method: 'POST', body}),
  logout: () => request('/auth/logout', {method: 'POST', body: {}}),
  reply: (runId, body, key) => request(`/runs/${id(runId)}/messages`, {method: 'POST', body, idempotencyKey: key}),
  health: signal => request('/health', {signal}),
  runs: (params, signal) => request(`/runs${query(params)}`, {signal}),
  createRun: (body, key) => request('/runs', {method: 'POST', body, idempotencyKey: key}),
  run: (runId, signal) => request(`/runs/${id(runId)}`, {signal}),
  events: (runId, signal) => request(`/runs/${id(runId)}/events?limit=100`, {signal}),
  result: (runId, signal) => request(`/runs/${id(runId)}/result`, {signal}),
  approvals: signal => request('/approvals?status=PENDING', {signal}),
  decide: (approvalId, body, key) => request(`/approvals/${id(approvalId)}/decision`, {method: 'POST', body, idempotencyKey: key}),
  tools: signal => request('/tools', {signal})
};
