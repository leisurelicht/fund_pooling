import { ref, shallowRef } from 'vue'
import { ApiError } from '@/api/client'
import type { TransactionInput, TransferInput } from '@/types/transactions'

/** 回执丢失时，只能以原始参数和原键重试，避免将旧回执当作修改后的保存结果。 */
export function useEntrySubmission<Input extends TransactionInput | TransferInput, Result>(
  create: (data: Input) => Promise<Result>, onSaved: (result: Result) => void,
) {
  const busy = ref(false)
  const error = ref('')
  const pending = shallowRef<Input | null>(null)

  async function send(data: Input) {
    if (busy.value) return
    busy.value = true
    error.value = ''
    let result: Result
    try {
      result = await create(data)
    } catch (e) {
      // 重试时遇到鉴权或限流错误，仍不能确定第一次写入是否成功。
      if (e instanceof ApiError && e.status < 500 && e.status !== 408) {
        if (e.status === 400 || e.status === 409) pending.value = null
        error.value = e.message
      } else {
        pending.value = data
      }
      return
    } finally {
      busy.value = false
    }
    pending.value = null
    onSaved(result)
  }

  function save(data: Input) {
    if (!pending.value) return send({ ...data })
  }
  function retry() {
    if (pending.value) return send(pending.value)
  }
  return { busy, error, pending, save, retry }
}
