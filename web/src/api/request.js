import axios from 'axios'

const request = axios.create({
  baseURL: '',
  timeout: 10000,
})

request.interceptors.request.use((config) => {
  const token = localStorage.getItem('token')
  if (token) {
    config.headers.Authorization = token
  }
  return config
})

request.interceptors.response.use(
  (response) => response.data,
  (error) => {
    const status = error.response?.status
    const data = error.response?.data
    const shouldLogout =
      status === 401 || (status === 403 && data?.error === 'admin_required')
    if (shouldLogout) {
      localStorage.removeItem('token')
      if (!window.location.pathname.replace(/\/+$/, '').endsWith('/ui/login')) {
        window.location.href = '/ui/login'
      }
    }
    if (data && typeof data === 'object') {
      return Promise.reject({ status, ...data })
    }
    return Promise.reject(error)
  }
)

export default request
