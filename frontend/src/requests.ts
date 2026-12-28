import { reactive, onBeforeUnmount } from 'vue'

/** 为历史和当前状态分别管理请求轮次、超时和错误，局部重试沿用调用方的固定参数。
 * 同名请求替换时立即取消旧请求；只有当前轮次可以发布响应。卸载后释放全部连接。
 */
export function useRequests() {
  const errors=reactive<Record<string,string>>({})
  const busy=reactive<Record<string,boolean>>({})
  const controllers=new Map<string,AbortController>()
  const rounds=new Map<string,number>()

  /** 读取同源 v2 JSON，保留 404 和 422 的语义；所有请求受调用轮次的 signal 控制。 */
  async function get<T>(path:string,signal:AbortSignal):Promise<T> {
    const response=await fetch('/api/v2/'+path,{signal})
    if(!response.ok) {
      const data=await response.json().catch(()=>null)
      const parameter=data?.detail?.parameter??''
      throw Error(response.status===404?'未知代码或批次':response.status===422?
        '参数或范围无效 '+parameter:'数据读取失败')
    }
    return response.json()
  }

  /** 执行某模块的一次请求。网络副作用被局限在 fn 内，旧轮次的成功和异常均不发布。 */
  async function run<T>(name:string,fn:(signal:AbortSignal)=>Promise<T>,publish:(data:T)=>void) {
    controllers.get(name)?.abort()
    const controller=new AbortController(), round=(rounds.get(name)??0)+1
    controllers.set(name,controller); rounds.set(name,round)
    errors[name]=''; busy[name]=true
    const timer=setTimeout(()=>controller.abort(),15000)
    try {
      const value=await fn(controller.signal)
      if(rounds.get(name)===round) publish(value)
    } catch(e) {
      if(rounds.get(name)===round) errors[name]=controller.signal.aborted?'读取超时，请重试':(e as Error).message
    } finally {
      clearTimeout(timer)
      if(rounds.get(name)===round) busy[name]=false
    }
  }

  /** 主筛选器变化时取消对应模块，同时失效已在微任务队列中的迟到结果。 */
  function cancel(name:string) {
    rounds.set(name,(rounds.get(name)??0)+1)
    controllers.get(name)?.abort()
    busy[name]=false
    errors[name]=''
  }
  onBeforeUnmount(()=>{ /* 各模块独立取消，历史慢请求不影响实时状态刷新。 */ for(const name of controllers.keys()) cancel(name) })
  return {errors,busy,get,run,cancel}
}
