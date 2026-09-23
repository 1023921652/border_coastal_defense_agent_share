// JWT payload 解析：前端只解析不验签，签名校验由后端做

export interface JwtPayload {
  sub: string           // user_id（字符串）
  tenant_id: number
  iat: number           // 签发秒级
  exp: number           // 过期秒级
  jti: string
  type: 'access' | 'refresh'
  roles?: string[]
  scopes?: string[]
}

/** 解析 JWT，失败返回 null */
export function decodeJwt(token: string): JwtPayload | null {
  try {
    const part = token.split('.')[1]
    if (!part) return null
    // base64url → base64
    const b64 = part.replace(/-/g, '+').replace(/_/g, '/')
    // 处理 UTF-8 中文字符：每个字节转 %XX 后由 decodeURIComponent 还原
    // 注意不能用 escape() 包裹——escape 会先把 % 编码成 %25，导致二次编码后 JSON.parse 失败
    const json = decodeURIComponent(
      atob(b64)
        .split('')
        .map((c) => `%${c.charCodeAt(0).toString(16).padStart(2, '0')}`)
        .join(''),
    )
    return JSON.parse(json) as JwtPayload
  } catch {
    return null
  }
}

/** 判断 payload 是否已过期；skewSec 偏移避免临界过期（默认 30s 提前判过期） */
export function isExpired(payload: JwtPayload, skewSec = 30): boolean {
  return Date.now() / 1000 + skewSec >= payload.exp
}
