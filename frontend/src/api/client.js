import axios from 'axios'

/**
 * 统一的 HTTP 客户端。
 *
 * baseURL 固定为相对路径 /api：
 *   · 开发时由 Vite proxy 转发到 127.0.0.1:8000
 *   · 生产时前端由 FastAPI 同源托管，直接命中
 * 所以前端代码里永远不需要写主机名和端口。
 */
export const client = axios.create({
  baseURL: '/api',
  timeout: 30000,
  headers: { 'Content-Type': 'application/json' },
})

/**
 * 把 axios 的错误压成一条人话消息。
 *
 * 后端的错误统一走 FastAPI 的 detail 字段（可能是字符串，
 * 也可能是校验错误的数组）。这里都归一化成 Error.message，
 * 组件里就不用再关心响应体长什么样。
 */
client.interceptors.response.use(
  (res) => res.data,
  (error) => {
    const detail = error.response?.data?.detail

    let message
    if (typeof detail === 'string' && detail) {
      message = detail
    } else if (Array.isArray(detail) && detail.length) {
      // Pydantic 校验错误：[{loc, msg, type}, ...]
      message = detail.map((d) => d.msg || JSON.stringify(d)).join('；')
    } else if (error.code === 'ECONNABORTED') {
      message = '请求超时，后端可能正在忙'
    } else if (!error.response) {
      message = '连不上后端服务，请确认后端已启动（python run_backend.py）'
    } else {
      message = error.response.statusText || `请求失败（${error.response.status}）`
    }

    const wrapped = new Error(message)
    wrapped.status = error.response?.status
    wrapped.detail = detail
    return Promise.reject(wrapped)
  }
)

export default client
