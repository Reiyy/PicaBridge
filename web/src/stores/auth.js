import { defineStore } from 'pinia'
import { ref } from 'vue'
import request from '../api/request'

export const useAuthStore = defineStore('auth', () => {
  const token = ref(localStorage.getItem('token') || '')
  const user = ref(null)

  // 解析 JWT payload
  function parseJwt(jwt) {
    try {
      if (!jwt || typeof jwt !== 'string') return null
      const parts = jwt.split('.')
      if (parts.length !== 3) return null
      const base64 = parts[1].replace(/-/g, '+').replace(/_/g, '/')
      const padded = base64.padEnd(base64.length + ((4 - (base64.length % 4)) % 4), '=')
      const binary = atob(padded)
      const bytes = Uint8Array.from(binary, (c) => c.charCodeAt(0))
      const jsonStr = new TextDecoder('utf-8').decode(bytes)
      return JSON.parse(jsonStr)
    } catch {
      return null
    }
  }

  // 根据 JWT 中的 user_id 获取用户信息
  async function fetchUser() {
    const payload = parseJwt(token.value)
    if (!payload?.user_id) {
      throw new Error('无效的登录令牌')
    }
    const res = await request.get(`/pbapi/users/${payload.user_id}`)
    if (res.code === 200 && res.data) {
      user.value = res.data
    }
  }

  async function login(email, password) {
    const res = await request.post('/auth/sign-in', { email, password })
    if (res.code === 200 && res.data?.token) {
      token.value = res.data.token
      localStorage.setItem('token', res.data.token)
      try {
        await fetchUser()
      } catch (e) {
        logout()
        if (e?.status === 403 || e?.code === 403) {
          throw { ...e, message: '无管理员权限，仅 official 用户组可登录管理后台' }
        }
        throw e
      }
    }
    return res
  }

  function logout() {
    token.value = ''
    user.value = null
    localStorage.removeItem('token')
  }

  return { token, user, login, logout, fetchUser }
})
