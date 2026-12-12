import axios, { AxiosError } from 'axios'
import { useAuth } from '../store/auth'

export type Rec = Record<string, any>

export const api = axios.create({ baseURL: '/api/v1', timeout: 60000 })

api.interceptors.request.use((cfg) => {
  const t = useAuth.getState().token
  if (t) cfg.headers.Authorization = `Bearer ${t}`
  return cfg
})

api.interceptors.response.use(
  (r) => r,
  (err: AxiosError) => {
    const url = String(err.config?.url ?? '')
    if (err.response?.status === 401 && !url.includes('/auth/login')) useAuth.getState().logout()
    return Promise.reject(err)
  },
)

/** Human-readable message from FastAPI `{detail}` or the platform `{error:{message}}` shapes. */
export function errMsg(e: unknown): string {
  const ax = e as AxiosError<any>
  const d = ax?.response?.data
  if (d) {
    if (typeof d === 'string') return d
    if (d.error?.message) return String(d.error.message)
    if (typeof d.detail === 'string') return d.detail
    if (Array.isArray(d.detail)) {
      return d.detail.map((x: any) => `${(x.loc ?? []).slice(1).join('.')}: ${x.msg}`).join('; ')
    }
    if (d.message) return String(d.message)
  }
  if (ax?.response) return `${ax.response.status} ${ax.response.statusText}`
  if (ax?.code === 'ERR_NETWORK' || ax?.message === 'Network Error') return 'Cannot reach the simulator API'
  return (e as Error)?.message ?? 'Unknown error'
}

/** Structured body (e.g. switching rejection details) when the server replied with one. */
export function errBody(e: unknown): Rec | null {
  const d = (e as AxiosError<any>)?.response?.data
  return d && typeof d === 'object' ? d : null
}

export const get = <T = any>(url: string, params?: Rec) => api.get<T>(url, { params }).then((r) => r.data)
export const post = <T = any>(url: string, body?: Rec) => api.post<T>(url, body ?? {}).then((r) => r.data)
export const put = <T = any>(url: string, body?: Rec) => api.put<T>(url, body ?? {}).then((r) => r.data)
export const patch = <T = any>(url: string, body?: Rec) => api.patch<T>(url, body ?? {}).then((r) => r.data)
export const del = <T = any>(url: string) => api.delete<T>(url).then((r) => r.data)
