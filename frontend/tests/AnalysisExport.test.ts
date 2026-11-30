import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, expect, it, vi } from 'vitest'
import { exportAnalyses, type AnalysisSummary } from '../src/api'
import ReviewView from '../src/components/ReviewView.vue'

vi.mock('../src/api', async importOriginal => ({
  ...await importOriginal<typeof import('../src/api')>(),
  exportAnalyses: vi.fn(),
}))
const mockExport = vi.mocked(exportAnalyses)

const diagnostics = { changedFileCount: 1, changedFlowCount: 0, impactCount: 0, parseErrorFiles: 0 }
const summary: AnalysisSummary = {
  id: 5, project_id: 1, created_by: 1, task_type: 'pull_request', title: '导出审阅记录', user_prompt: '',
  base_ref: 'main', head_ref: 'feature', base_sha: 'a'.repeat(40), head_sha: 'b'.repeat(40),
  status: 'completed', llm_status: 'not_requested', headline: '接口变更', diagnostics,
  review_count: 0, latest_verdict: null, created_at: 1761962400,
}

function render() {
  return mount(ReviewView, {
    props: {
      projectId: 7, canWrite: true, currentUserId: 1, memberCount: 2, llmConfigured: false,
      analyses: [summary], commits: [], refsData: null,
    },
  })
}

beforeEach(() => {
  mockExport.mockReset()
  vi.stubGlobal('URL', Object.assign(URL, {
    createObjectURL: vi.fn(() => 'blob:export'),
    revokeObjectURL: vi.fn(),
  }))
  // jsdom 不支持真实下载，锚点点击会触发未实现的导航；测试里只关心调用参数。
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
})

it('默认导出全部记录', async () => {
  mockExport.mockResolvedValue(new Blob(['# x'], { type: 'text/markdown' }))
  const wrapper = render()

  await wrapper.get('.pr-export button').trigger('click')
  await flushPromises()

  expect(mockExport).toHaveBeenCalledWith(7, '', '')
})

it('按填写的日期范围导出', async () => {
  mockExport.mockResolvedValue(new Blob(['# x'], { type: 'text/markdown' }))
  const wrapper = render()

  await wrapper.get('input[aria-label="导出起始日期"]').setValue('2026-11-01')
  await wrapper.get('input[aria-label="导出结束日期"]').setValue('2026-11-30')
  await wrapper.get('.pr-export button').trigger('click')
  await flushPromises()

  expect(mockExport).toHaveBeenCalledWith(7, '2026-11-01', '2026-11-30')
})

it('导出失败时展示接口返回的提示', async () => {
  mockExport.mockRejectedValue(new Error('起始日期不能晚于结束日期。'))
  const wrapper = render()

  await wrapper.get('.pr-export button').trigger('click')
  await flushPromises()

  expect(wrapper.get('.alert-bar.err').text()).toContain('起始日期不能晚于结束日期。')
})