// IndexedDB 图片存储 + base64 ↔ Blob 转换工具
// 双角色：
//   1) 旧 localStorage 持久化（saveImage / loadImage / deleteImages / migrateImagePrefix）
//      ← 保留兼容，新代码改走后端资产
//   2) Phase 2 资产 LRU 缓存（cacheGet / cachePut / cacheEvict）：
//      下载的资产 Blob 缓存到本地，避免重复网络请求
//
// DB 名 v3_chat_db，store 名 images，keyPath = id
// 缓存上限：CACHE_MAX_ENTRIES 条 / CACHE_MAX_BYTES 字节；超限 LRU 淘汰

const DB_NAME = 'v3_chat_db'
const DB_VERSION = 1
const STORE_NAME = 'images'

// LRU 缓存上限
const CACHE_MAX_ENTRIES = 200
const CACHE_MAX_BYTES = 300 * 1024 * 1024   // 300MB
// 单条目估算字段大小（id + blob + meta）；写入时记 last_access_at 便于 LRU 淘汰

let dbPromise: Promise<IDBDatabase> | null = null

function openDB(): Promise<IDBDatabase> {
  if (dbPromise) return dbPromise
  dbPromise = new Promise((resolve, reject) => {
    if (typeof indexedDB === 'undefined') {
      reject(new Error('IndexedDB unavailable'))
      return
    }
    const req = indexedDB.open(DB_NAME, DB_VERSION)
    req.onupgradeneeded = () => {
      const db = req.result
      if (!db.objectStoreNames.contains(STORE_NAME)) {
        db.createObjectStore(STORE_NAME, { keyPath: 'id' })
      }
    }
    req.onsuccess = () => resolve(req.result)
    req.onerror = () => reject(req.error)
  })
  return dbPromise
}

function tx(db: IDBDatabase, mode: IDBTransactionMode): IDBObjectStore {
  return db.transaction(STORE_NAME, mode).objectStore(STORE_NAME)
}

function promisify<T>(req: IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    req.onsuccess = () => resolve(req.result)
    req.onerror = () => reject(req.error)
  })
}

/** 存一张图片（覆盖式） */
export async function saveImage(id: string, blob: Blob): Promise<void> {
  try {
    const db = await openDB()
    await promisify(tx(db, 'readwrite').put({ id, blob }))
  } catch (e) {
    console.warn('[imageStore] saveImage failed:', e)
  }
}

/** 取一张图片；不存在或出错返回 null */
export async function loadImage(id: string): Promise<Blob | null> {
  try {
    const db = await openDB()
    const rec = await promisify<{ id: string; blob: Blob } | undefined>(
      tx(db, 'readonly').get(id) as IDBRequest<{ id: string; blob: Blob } | undefined>,
    )
    return rec?.blob ?? null
  } catch (e) {
    console.warn('[imageStore] loadImage failed:', e)
    return null
  }
}

/** 批量删图片（按 id 列表） */
export async function deleteImages(ids: string[]): Promise<void> {
  if (!ids.length) return
  try {
    const db = await openDB()
    const store = tx(db, 'readwrite')
    await Promise.all(ids.map(id => promisify(store.delete(id))))
  } catch (e) {
    console.warn('[imageStore] deleteImages failed:', e)
  }
}

/** 删除所有以 prefix 开头的图片（clear 时按 tenant 批量删） */
export async function deleteByPrefix(prefix: string): Promise<void> {
  try {
    const db = await openDB()
    const store = tx(db, 'readwrite')
    // getAllKeys 返回 IDBValidKey[]；keyPath='id' 为 string，故可断言为 string[]
    const keys = (await promisify(store.getAllKeys())) as unknown as string[]
    const matched = keys.filter((k) => typeof k === 'string' && k.startsWith(prefix))
    await Promise.all(matched.map((k) => promisify(store.delete(k))))
  } catch (e) {
    console.warn('[imageStore] deleteByPrefix failed:', e)
  }
}

/**
 * 把所有以 oldPrefix 开头的图片 id 改名到 newPrefix 前缀。
 * 用于会话 scope 迁移（旧 tenant → 新 userId）：IndexedDB 不支持 rename，需逐条读+写+删。
 * 单条失败 per-key 容错，不阻塞整体迁移。
 */
export async function migrateImagePrefix(oldPrefix: string, newPrefix: string): Promise<void> {
  if (!oldPrefix || oldPrefix === newPrefix) return
  try {
    const db = await openDB()
    const store = tx(db, 'readwrite')
    const keys = (await promisify(store.getAllKeys())) as unknown as string[]
    const matched = keys.filter((k) => typeof k === 'string' && k.startsWith(oldPrefix))
    for (const oldId of matched) {
      const newId = newPrefix + oldId.slice(oldPrefix.length)
      const rec = await promisify<{ id: string; blob: Blob } | undefined>(
        store.get(oldId) as IDBRequest<{ id: string; blob: Blob } | undefined>,
      )
      if (!rec) continue
      try {
        await promisify(store.put({ id: newId, blob: rec.blob }))
        await promisify(store.delete(oldId))
      } catch {
        // per-key 容错：单条迁移失败不阻塞其他
      }
    }
  } catch (e) {
    console.warn('[imageStore] migrateImagePrefix failed:', e)
  }
}

// ============ Phase 2: 资产 LRU 缓存 ============
// 缓存 key 用 'asset:<assetId>' 前缀（与旧 'img_<scope>_' 不冲突）
// 每条记录 { id, blob, last_access_at, size }

const ASSET_KEY_PREFIX = 'asset:'
const _sizeMap = new Map<string, number>()      // 内存维护 size 索引，避免每次 getAll 探测

function assetKey(assetId: string): string {
  return `${ASSET_KEY_PREFIX}${assetId}`
}

/** 从 LRU 缓存读资产；命中时更新 last_access_at（后台异步，不阻塞返回） */
export async function cacheGet(assetId: string): Promise<Blob | null> {
  const key = assetKey(assetId)
  try {
    const db = await openDB()
    const rec = await promisify<{ id: string; blob: Blob; last_access_at?: number } | undefined>(
      tx(db, 'readonly').get(key) as IDBRequest<
        { id: string; blob: Blob; last_access_at?: number } | undefined
      >,
    )
    if (!rec) return null
    // 异步更新 access 时间（best-effort，不阻塞读）
    void _touch(key, rec.blob)
    return rec.blob
  } catch (e) {
    console.warn('[imageStore] cacheGet failed:', e)
    return null
  }
}

/** 写入 LRU 缓存；触发淘汰（命中 CACHE_MAX_BYTES 或 CACHE_MAX_ENTRIES 时淘汰最旧） */
export async function cachePut(assetId: string, blob: Blob): Promise<void> {
  const key = assetKey(assetId)
  try {
    const db = await openDB()
    const now = Date.now()
    await promisify(
      tx(db, 'readwrite').put({ id: key, blob, last_access_at: now, size: blob.size }),
    )
    _sizeMap.set(key, blob.size)
    // 异步淘汰（不阻塞写入返回）
    void cacheEvict()
  } catch (e) {
    console.warn('[imageStore] cachePut failed:', e)
  }
}

/** 显式触发 LRU 淘汰：超 CACHE_MAX_BYTES 时按 last_access_at asc 删一半 */
export async function cacheEvict(): Promise<void> {
  try {
    const db = await openDB()
    const store = tx(db, 'readwrite')
    const all = (await promisify(
      store.getAll(),
    )) as Array<{ id: string; blob: Blob; last_access_at?: number; size?: number }>
    const cached = all.filter((r) => r.id.startsWith(ASSET_KEY_PREFIX))
    if (cached.length <= CACHE_MAX_ENTRIES) {
      const totalBytes = cached.reduce((s, r) => s + (r.size ?? r.blob.size), 0)
      if (totalBytes <= CACHE_MAX_BYTES) return
    }
    // 按 last_access_at 升序（最旧在前）；删前一半
    cached.sort((a, b) => (a.last_access_at ?? 0) - (b.last_access_at ?? 0))
    const toDrop = cached.slice(0, Math.ceil(cached.length / 2))
    await Promise.all(toDrop.map((r) => promisify(store.delete(r.id))))
    // 同步内存索引
    for (const r of toDrop) _sizeMap.delete(r.id)
  } catch (e) {
    console.warn('[imageStore] cacheEvict failed:', e)
  }
}

async function _touch(key: string, blob: Blob): Promise<void> {
  try {
    const db = await openDB()
    await promisify(
      tx(db, 'readwrite').put({
        id: key,
        blob,
        last_access_at: Date.now(),
        size: blob.size,
      }),
    )
  } catch {
    // touch 失败不影响读流程
  }
}

/** 删除指定 assetId 的缓存（如对应消息被删） */
export async function cacheDelete(assetId: string): Promise<void> {
  const key = assetKey(assetId)
  try {
    const db = await openDB()
    await promisify(tx(db, 'readwrite').delete(key))
    _sizeMap.delete(key)
  } catch (e) {
    console.warn('[imageStore] cacheDelete failed:', e)
  }
}

// ============ base64 ↔ Blob 转换 ============

/** base64（含或不含 data: 前缀）→ Blob */
export function base64ToBlob(b64: string): Blob {
  let mime = 'image/jpeg'
  let raw = b64
  if (b64.startsWith('data:')) {
    const m = b64.match(/^data:([^;]+);base64,(.*)$/)
    if (m) {
      mime = m[1]
      raw = m[2]
    }
  }
  const binary = atob(raw)
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i)
  return new Blob([bytes], { type: mime })
}

/** Blob → base64（带 data: 前缀，方便 <img src> 直接用） */
export function blobToBase64(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(reader.result as string)
    reader.onerror = () => reject(reader.error)
    reader.readAsDataURL(blob)
  })
}
