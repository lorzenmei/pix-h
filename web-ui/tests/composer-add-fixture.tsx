import { useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { initLanguage } from '../src/i18n'
import { AttachmentBar, type AttachedFile } from '../src/components/AttachmentBar'
import { appendFolderPath, insertModePrefix, insertSkillPrefix } from '../src/components/composerAddData'
import { ComposerAddPopup } from '../src/components/ComposerAddPopup'
import { isScreenshot, ScreenshotDraft, type ScreenshotAttachment, type ScreenshotBridge } from '../src/components/ScreenshotButton'
import { SketchDialog } from '../src/components/SketchDialog'

function Fixture() {
  const cardRef = useRef<HTMLDivElement>(null)
  const [draft, setDraft] = useState('')
  const [screenshots, setScreenshots] = useState<ScreenshotAttachment[]>([])
  const [attachments, setAttachments] = useState<AttachedFile[]>([])
  const [sketchOpen, setSketchOpen] = useState(false)
  const [error, setError] = useState('')
  const [fileClicks, setFileClicks] = useState(0)
  const desktop = (window as Window & { pixDesktop?: ScreenshotBridge & { chooseFolder?: () => Promise<string | null> } }).pixDesktop

  return (
    <div ref={cardRef} className="composer-card" style={{ margin: '260px 20px 20px' }}>
      <AttachmentBar files={attachments} onRemove={i => setAttachments(prev => prev.filter((_, idx) => idx !== i))} />
      <ScreenshotDraft screenshots={screenshots} onRemove={i => setScreenshots(prev => prev.filter((_, idx) => idx !== i))} />
      <textarea id="prompt" value={draft} onChange={e => setDraft(e.target.value)} />
      <div className="composer-bar">
        <ComposerAddPopup
          anchorRef={cardRef}
          currentModel={{ provider: 'openai', id: 'gpt-4o' }}
          nativeScreenshotSupported={Boolean(desktop?.captureScreenshot)}
          onAttachFiles={() => {
            setFileClicks(n => n + 1)
            setAttachments(prev => prev.some(f => f.name === 'notes.py') ? prev : [...prev, {
              path: 'C:\\workspace\\demo\\notes.py',
              name: 'notes.py',
              size: 42,
              is_image: false,
              mime: 'text/x-python',
              badge: 'File',
              mode_desc: 'File Attachment',
            }])
          }}
          onScreenshot={() => {
            if (!desktop?.captureScreenshot) return
            void desktop.captureScreenshot('en', 'dark').then(res => {
              if (isScreenshot(res)) setScreenshots(prev => [...prev, res])
            }).catch(e => setError(String(e)))
          }}
          onSketch={() => setSketchOpen(true)}
          onAttachFolder={() => setDraft(prev => appendFolderPath(prev, 'C:\\workspace\\demo'))}
          onInsertGoal={() => setDraft(prev => insertModePrefix(prev, 'goal'))}
          onInsertPlan={() => setDraft(prev => insertModePrefix(prev, 'plan'))}
          onInsertSkill={name => setDraft(prev => insertSkillPrefix(prev, name))}
        />
        <span id="file-clicks">{fileClicks}</span>
        <span id="error">{error}</span>
      </div>
      {sketchOpen && (
        <SketchDialog
          onClose={() => setSketchOpen(false)}
          onAttach={file => {
            const reader = new FileReader()
            reader.onload = () => {
              setAttachments(prev => [...prev, {
                path: `clipboard/${file.name}`,
                name: file.name,
                size: file.size,
                is_image: true,
                mime: 'image/png',
                badge: 'Native',
                mode_desc: 'Native Vision Input',
                preview_url: String(reader.result || ''),
              }])
            }
            reader.readAsDataURL(file)
          }}
        />
      )}
    </div>
  )
}

void initLanguage().catch(() => {})
createRoot(document.getElementById('root')!).render(<Fixture />)
