/**
 * 环境编辑器的草稿状态（zustand store）：一道题当前的四层参数、每一项改动的来源、锁定的参数，以及撤销。
 *
 * 一个打开的任务包一个 store：Workspace 让编辑器和助手订阅同一个 store，切题时关闭旧 store 的卸载补写。
 * 使用方是 Editor、Assistant 和 App（预览题面、创建分支）。
 *
 * 持久化：草稿记在服务器上（后端 workspace/drafts.py），一道题一份快照。
 * 打开题包时 App 先把它取回来（loadDraft），和清单一起交给 createDraft；之后每次提交把整份快照写到服务器。
 * 快照的字段：
 *
 *   { params: {...},               // 当前生效的参数
 *     base: {...},                 // 基线：原题默认值，或作为起点的那个分支的参数
 *     parent: null | '<分支编号>',   // 基线来自哪个分支；null 表示原题默认值
 *     sources: { <参数名>: 'manual' | 'ai' | 'preset' },  // 与基线不同的参数来自哪里
 *     locked: ['<参数名>', …] }      // 锁定的参数
 *
 * sources、locked 初始为空，parent 初始为 null：刚打开一道题时没有任何改动，也没有基线分支。
 * revision 与 history 不保存，重新打开这道题时从 0 和空开始，所以撤销不到上次打开之前的操作。
 *
 * 以前草稿记在浏览器的 localStorage 里（键是 studio:draft:1:<题包键>:<清单版本>）：服务器上还没有这道题的草稿时，
 * 第一次打开会把浏览器里那份搬过去，搬完删掉。
 */
import { create } from 'zustand'
import { keyOf, request, type Branch, type Package, type Params, type Source, type Spec } from '../environment'

/** 可以原样存进服务器的一份草稿。
 * 字段见文件顶部的说明。
 */
export type Snapshot = {
  params: Params
  base: Params
  parent: string | null
  sources: Partial<Record<string, Source>>
  locked: string[]
}
/**
 * 草稿 store 的全部状态。
 * revision 每次提交加一：助手建议带着生成时的 revision，applyPatch 据此拒绝过期的建议；
 * history 是撤销栈，最多保留 40 步；saved 为 false 表示写不到服务器上（界面显示"草稿未保存"）。
 */
interface Draft extends Snapshot {
  revision: number
  history: Snapshot[]
  saved: boolean
  applyPatch: (patch: Params, source: Source, revision?: number) => void
  toggleLock: (name: string) => void
  fromBranch: (branch?: Branch) => void
  undo: () => void
  /** 题包关掉时调用：不再参与页面卸载时的补写。 */
  close: () => void
}

/** 从 store 里挑出快照的字段（丢掉 revision、history 等），用于存盘和压入撤销栈。 */
function snapshot({ params, base, parent, sources, locked }: Snapshot): Snapshot {
  return { params, base, parent, sources, locked }
}

/**
 * 保存过的快照能不能用在当前的声明上：sources 是对象，locked 是数组，参数的个数与声明的默认值相同，并且每个声明的参数在 params 和 base 里都有。
 * 对不上（清单版本变了，或者存的是坏数据、旧格式的数据）就不能用。
 */
function usable(data: unknown, spec: Spec): data is Snapshot {
  if (!data || typeof data !== 'object') return false
  const { params, base, sources, locked } = data as Partial<Snapshot>
  return !!sources && typeof sources === 'object' && Array.isArray(locked) && !!params && !!base
    && Object.keys(params).length === Object.keys(spec.defaults).length
    && Object.keys(spec.defaults).every(k => k in params && k in base)
}

/** 从服务器取一道题保存过的草稿（GET drafts/<题包键>）。没有保存过或者一时读不到时是 undefined，这道题按新草稿打开，不妨碍打开它。 */
export async function loadDraft(key: string, signal?: AbortSignal): Promise<Snapshot | undefined> {
  try { return (await request<{ draft: Snapshot | null }>('drafts/' + key, undefined, signal)).draft ?? undefined }
  catch { return undefined }
}

// 以前草稿记在浏览器里时的键的前缀：studio:draft:1:<题包键>:<清单版本>。
const LEGACY = 'studio:draft:1:'
// 页面即将卸载时还有草稿没写完的那些题包，各登记一个补写的函数；写完或者题包关掉时注销。
const flushing = new Set<() => void>()
// 刷新或关掉标签页时补发还没写出去的那一份：keepalive 让请求在页面没了之后照样发完。
window.addEventListener('pagehide', () => { for (const flush of flushing) flush() })

/**
 * 为一道题建草稿 store。
 * item 是任务包，spec 是它的参数声明（GET /api/packages/<评测>/<任务编号>），saved 是服务器上保存过的草稿（loadDraft 的结果，可以没有）。
 * 一个打开的任务包一个 store：换题包时按新的 manifest 和快照创建，刷新目录不重建。
 */
export function createDraft(item: Package, spec: Spec, saved?: Snapshot) {
  const key = keyOf(item)
  // 初始快照：参数和基线都是原题默认值。
  const initial: Snapshot = { base: spec.defaults, params: spec.defaults, parent: null, sources: {}, locked: [] }
  // 浏览器里以前存的草稿（那时候草稿记在 localStorage 里）：键是 studio:draft:1:<题包键>:<清单版本>。
  // 清单版本不是当前的那几个键已经恢复不了，顺手删掉；当前版本的那份和声明对得上时留在 legacy 里。
  let legacy: Snapshot | undefined
  const stale: string[] = []
  const current = `${LEGACY}${key}:${spec.version}`
  try {
    for (const name of Object.keys(localStorage).filter(name => name.startsWith(`${LEGACY}${key}:`))) {
      if (name !== current) stale.push(name)
    }
    const data: unknown = JSON.parse(localStorage.getItem(current) || 'null')
    if (usable(data, spec)) legacy = snapshot(data)
    else stale.push(current)
  } catch { /* 隐私模式禁用了 localStorage，或者存的是坏数据：都按没有存过处理。 */ }
  // 服务器上保存过的草稿，只有它和当前的声明对得上才用；用它的时候浏览器里那份不再需要。
  let restored = initial
  if (usable(saved, spec)) { restored = snapshot(saved); if (legacy) stale.push(current) }
  else if (legacy) {
    // 服务器上还没有这道题的草稿：用浏览器里那份，并搬到服务器上，搬完删掉。
    restored = legacy
    void request('drafts/' + key, { version: spec.version, draft: legacy })
      .then(() => { try { localStorage.removeItem(current) } catch { /* 留着也不影响。 */ } })
      .catch(() => { /* 没搬过去就留在浏览器里，下次打开这道题再搬。 */ })
  }
  for (const name of stale) { try { localStorage.removeItem(name) } catch { /* 删不掉也不妨碍打开这道题。 */ } }

  return create<Draft>((set, get) => {
    // 写到服务器：同一时刻只有一个请求在途。连着提交时（拖着滑块）等在途的那个回来再发最新的一份，后写的总是后到。
    let writing = false, again = false
    async function store() {
      if (writing) { again = true; return }
      writing = true
      try {
        await request('drafts/' + key, { version: spec.version, draft: snapshot(get()) })
        if (!get().saved) set({ saved: true })
      } catch { if (get().saved) set({ saved: false }) }
      finally { writing = false; if (again) { again = false; void store() } }
    }
    /**
     * 提交一份新快照：先更新内存（revision 加一，并把当前状态压入撤销栈，只留最近 40 步），再写服务器。
     * 界面立刻反映这次提交；写不写得进去只影响 saved。
     */
    function commit(next: Snapshot, history = [...get().history.slice(-39), snapshot(get())]) {
      set({ ...next, history, revision: get().revision + 1 })
      void store()
    }
    // 页面卸载时还有请求在途（它带的不一定是最新的一份）：用 keepalive 补发一份最新的。
    const flush = () => {
      if (!writing && !again) return
      void fetch(`/api/drafts/${key}`, { method: 'POST', keepalive: true, headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ version: spec.version, draft: snapshot(get()) }) }).catch(() => { /* 发不出去就没有办法了，下次打开还是上一次写成功的那份。 */ })
    }
    flushing.add(flush)
    // 恢复的快照直接作为初始状态；revision 和撤销栈从零开始。
    // saved 先当作 true，第一次写的时候才知道能不能写。
    return {
      ...restored, revision: 0, history: [], saved: true,
      close() { flushing.delete(flush) },
      /**
       * 把一份改动合并进草稿。
       * patch 是要改的参数；source 记录改动的来源；revision 可选，给了就必须等于当前的 revision，否则说明草稿在建议生成之后改过，抛错"草稿已变化，请重新生成建议"。
       * 两种情况直接抛错：patch 里有题目没有声明的参数；要改的参数被锁定。
       * 回到基线值的参数从 sources 里删掉，与基线不同的参数记下来源。
       * 没有任何实际变化时不提交，revision 也不变。
       */
      applyPatch(patch, source, revision) {
        const d = get()
        if (revision !== undefined && revision !== d.revision) throw new Error('草稿已变化，请重新生成建议')
        const params = { ...d.params, ...patch }
        // 从"生成分支"切回"原题模式"（题目有 mode 这个参数，且默认是 original）时，其余参数一起恢复默认：原题模式下其他调整不生效。
        if (patch.mode === 'original' && spec.defaults.mode === 'original') Object.assign(params, spec.defaults)
        const changed = Object.keys(params).filter(k => params[k] !== d.params[k])
        if (!changed.length) return
        const sources = { ...d.sources }
        for (const k of changed) {
          if (!Object.hasOwn(spec.defaults, k)) throw new Error(`未知参数：${k}`)
          if (d.locked.includes(k)) throw new Error(`请先解锁 ${k}`)
          if (params[k] === d.base[k]) delete sources[k]
          else sources[k] = source
        }
        commit({ ...snapshot(d), params, sources })
      },
      /** 锁定或解锁一个参数。
       * 锁定的参数不能被助手建议或预设改动，手动调整也要先解锁。
       */
      toggleLock(name) {
        const d = get()
        const locked = d.locked.includes(name) ? d.locked.filter(k => k !== name) : [...d.locked, name]
        commit({ ...snapshot(d), locked })
      },
      /**
       * 以一个分支为基线重新开始（branch 省略时回到原题默认值）：参数和基线都取它的参数，它没有的用默认值补齐，并记下 parent。
       * 解除全部锁定、清空改动来源。
       * 这是一次普通的提交，所以可以撤销。
       */
      fromBranch(branch) {
        const params = { ...spec.defaults }
        for (const k of Object.keys(params)) params[k] = branch?.params[k] ?? params[k]
        commit({ ...initial, base: params, params, parent: branch?.branch_id ?? null })
      },
      /** 撤销一步：弹出栈顶的快照并提交它，被撤销的状态不再压回栈里。 */
      undo() {
        const history = get().history
        if (history.length) commit(history[history.length - 1], history.slice(0, -1))
      },
    }
  })
}
/** 草稿 store 的状态类型。
 * Editor、Assistant、App 的参数都用它。
 */
export type DraftState = ReturnType<ReturnType<typeof createDraft>['getState']>
