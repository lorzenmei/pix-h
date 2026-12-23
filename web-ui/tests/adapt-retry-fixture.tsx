import { useState } from 'react'
import { createRoot } from 'react-dom/client'
import { AdaptProgressDialog, type AdaptJobState } from '../src/components/AdaptProgressDialog'
import '../src/styles/theme.css'

const MODELS = [
  { provider: 'custom', id: 'Gemini 4 Hydrogen' },
  { provider: 'tencent-tokenplan', id: 'deepseek-v4-pro-202606' },
  { provider: 'tencent-tokenplan', id: 'hy4-preview' },
]

const FAILED_JOB: AdaptJobState = {
  id: 'job1',
  status: 'error',
  stage: 'error',
  model: 'custom/Gemini 4 Hydrogen',
  evidence_summary: '官方 npm 已核验 dsh-theme-holo@1.0.10 (4 文件)',
  elapsed_ms: 4200,
  steps: [
    { ts: Date.now() - 4000, stage: 'evidence', message: 'SHA-512 核验通过' },
    { ts: Date.now() - 3000, stage: 'generate', message: '正在调用 custom/Gemini 4 Hydrogen' },
    { ts: Date.now() - 2000, stage: 'repair', message: '模型输出被截断，正在提高输出预算重试（32K tokens）…' },
    { ts: Date.now() - 100, stage: 'error', message: 'AI 改造失败：模型多次返回不完整/无法解析的 JSON' },
  ],
  error: 'AI 改造失败：模型多次返回不完整/无法解析的 JSON。请更换输出能力更强的改造模型，或改用「粘贴源码」缩小输入后重试。',
}

function Fixture() {
  const [retriedWith, setRetriedWith] = useState<string>('')
  return <>
    <output id="retried">{retriedWith}</output>
    <AdaptProgressDialog
      job={FAILED_JOB}
      elapsedMs={4200}
      sourceLabel="dsh-theme-holo"
      draft={null}
      edited={false}
      approved={false}
      installing={false}
      cancelling={false}
      installError=""
      models={MODELS}
      onChangeTsx={() => {}}
      onToggleApproved={() => {}}
      onInstall={() => {}}
      onCancel={() => {}}
      onRetry={modelKey => setRetriedWith(modelKey ?? '(default)')}
      onClose={() => {}}
    />
  </>
}

createRoot(document.getElementById('root')!).render(<Fixture />)
