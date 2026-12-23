import { useState } from 'react'
import { createRoot } from 'react-dom/client'
import { initLanguage } from '../src/i18n'
import { ScreenshotButton, ScreenshotDraft, toPromptImages, type ScreenshotAttachment } from '../src/components/ScreenshotButton'

function Fixture() {
  const [screenshots, setScreenshots] = useState<ScreenshotAttachment[]>([])
  const [payload, setPayload] = useState('')
  return <>
    <ScreenshotButton captureKey="fixture" onCapture={shot => setScreenshots(prev => [...prev, shot])} onError={setPayload} />
    <input id="prompt" />
    <button id="preferences" type="button" onClick={() => {
      document.documentElement.dataset.theme = 'light'
      void initLanguage()
    }}>English and light theme</button>
    <ScreenshotDraft screenshots={screenshots} onRemove={index => setScreenshots(prev => prev.filter((_, i) => i !== index))} />
    <button id="send" type="button" onClick={() => setPayload(JSON.stringify({ type: 'prompt', text: 'fixture prompt', images: toPromptImages(screenshots) }))}>Send fixture</button>
    <output id="payload">{payload}</output>
  </>
}

createRoot(document.getElementById('root')!).render(<Fixture />)
