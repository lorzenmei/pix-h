import { useEffect, useMemo, useState } from 'react'
import {
  Check,
  Copy,
  Eye,
  File as FileIcon,
  FileCode,
  FileText,
  Film,
  Image as ImageIcon,
  Loader2,
  Music,
  X,
} from 'lucide-react'
import { apiPost } from '../api/client'
import { tr, useLanguage } from '../i18n'
import { copyToClipboard, ImageLightboxModal, type LightboxImageItem } from './AttachmentPreviewModal'
import { PixDialog } from './PixDialog'
import './AttachmentBar.css'

export const MAX_ATTACHMENTS = 8
export const MAX_UPLOAD_BYTES = 45 * 1024 * 1024

export interface AttachedFile {
  path: string
  name: string
  size: number
  is_image: boolean
  mime: string
  badge: string
  mode_desc: string
  preview_url?: string
}

export interface AttachmentModelHint {
  provider: string
  id: string
}

const VIDEO_EXTS = new Set(['.mp4', '.mov', '.webm', '.mkv', '.avi', '.m4v', '.3gp'])
const AUDIO_EXTS = new Set(['.mp3', '.wav', '.m4a', '.aac', '.ogg', '.oga', '.flac', '.opus', '.weba'])
const CODE_EXTS = new Set([
  '.py', '.ts', '.tsx', '.js', '.jsx', '.mjs', '.cjs', '.json', '.yaml', '.yml',
  '.toml', '.html', '.css', '.scss', '.rs', '.go', '.java', '.c', '.cpp', '.h',
  '.hpp', '.cs', '.sh', '.ps1', '.sql', '.xml', '.vue', '.svelte',
])
const TEXT_EXTS = new Set(['.pdf', '.md', '.txt', '.log', '.csv', '.tsv', '.docx', '.xlsx', '.pptx', '.rtf'])

function fileExtension(name: string): string {
  const dot = name.lastIndexOf('.')
  return dot >= 0 ? name.slice(dot).toLowerCase() : ''
}

function formatFileSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return ''
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

function readFileAsBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onerror = () => reject(new Error(tr('无法读取所选文件', 'Could not read the selected file')))
    reader.onload = () => {
      const result = typeof reader.result === 'string' ? reader.result : ''
      const comma = result.indexOf(',')
      if (comma < 0) {
        reject(new Error(tr('文件编码失败', 'Failed to encode file')))
        return
      }
      resolve(result.slice(comma + 1))
    }
    reader.readAsDataURL(file)
  })
}

export async function inspectLocalFiles(
  paths: string[],
  model?: AttachmentModelHint | null,
): Promise<{ items: AttachedFile[]; warnings: string[] }> {
  const cleaned = paths.filter((p): p is string => typeof p === 'string' && p.trim().length > 0)
  if (!cleaned.length) return { items: [], warnings: [] }
  return apiPost<{ items: AttachedFile[]; warnings: string[] }>('/api/attachments/inspect', {
    paths: cleaned,
    provider: model?.provider || '',
    model: model?.id || '',
  })
}

export async function uploadBrowserFile(
  file: File,
  model?: AttachmentModelHint | null,
): Promise<AttachedFile> {
  if (file.size > MAX_UPLOAD_BYTES) {
    throw new Error(tr('文件超过 45MB 上限', 'File exceeds the 45MB limit'))
  }
  const data_base64 = await readFileAsBase64(file)
  const res = await apiPost<{ item: AttachedFile }>('/api/attachments/upload', {
    name: file.name || 'attachment',
    mime: file.type || '',
    data_base64,
    provider: model?.provider || '',
    model: model?.id || '',
  })
  return res.item
}

function AttachmentFileIcon({ file }: { file: AttachedFile }) {
  const ext = fileExtension(file.name)
  const mime = (file.mime || '').toLowerCase()
  if (VIDEO_EXTS.has(ext) || mime.startsWith('video/')) return <Film size={15} aria-hidden="true" />
  if (AUDIO_EXTS.has(ext) || mime.startsWith('audio/')) return <Music size={15} aria-hidden="true" />
  if (CODE_EXTS.has(ext)) return <FileCode size={15} aria-hidden="true" />
  if (TEXT_EXTS.has(ext) || mime.startsWith('text/') || mime === 'application/pdf') {
    return <FileText size={15} aria-hidden="true" />
  }
  return <FileIcon size={15} aria-hidden="true" />
}

interface FilePreviewData {
  kind: 'image' | 'video' | 'audio' | 'text' | 'binary'
  name: string
  path: string
  size: number
  mime: string
  ext?: string
  media_url?: string
  content?: string
  truncated?: boolean
}

export async function previewLocalFile(path: string): Promise<FilePreviewData> {
  return apiPost<FilePreviewData>('/api/attachments/preview', { path })
}

export interface AttachmentBarProps {
  files: readonly AttachedFile[]
  onRemove: (index: number) => void
}

export function AttachmentBar({ files, onRemove }: AttachmentBarProps) {
  useLanguage()
  const [lightboxPath, setLightboxPath] = useState<string | null>(null)
  const [previewFile, setPreviewFile] = useState<AttachedFile | null>(null)
  const [previewState, setPreviewState] = useState<{
    loading: boolean
    data: FilePreviewData | null
    error: string
  }>({ loading: false, data: null, error: '' })
  const [copiedPath, setCopiedPath] = useState(false)
  const [copiedText, setCopiedText] = useState(false)

  const imageItems = useMemo<LightboxImageItem[]>(
    () =>
      files
        .filter(f => f.is_image)
        .map(f => ({
          id: f.path,
          title: f.name,
          src: `/api/media?path=${encodeURIComponent(f.path)}`,
          fallbackSrc: f.preview_url,
          path: f.path,
          meta: f.size > 0 ? formatFileSize(f.size) : undefined,
          badge: f.mode_desc || undefined,
        })),
    [files],
  )

  const activeLightboxIndex = useMemo(() => {
    if (!lightboxPath) return -1
    return imageItems.findIndex(f => f.id === lightboxPath)
  }, [lightboxPath, imageItems])

  useEffect(() => {
    if (!previewFile) {
      setPreviewState({ loading: false, data: null, error: '' })
      return
    }
    let alive = true
    setCopiedPath(false)
    setCopiedText(false)
    setPreviewState({ loading: true, data: null, error: '' })
    void previewLocalFile(previewFile.path)
      .then(data => {
        if (alive) setPreviewState({ loading: false, data, error: '' })
      })
      .catch(err => {
        if (alive) {
          setPreviewState({
            loading: false,
            data: null,
            error: err instanceof Error ? err.message : String(err),
          })
        }
      })
    return () => { alive = false }
  }, [previewFile?.path])

  if (!files.length) return null

  return (
    <>
      <div className="pix-attach-bar" role="list" aria-label={tr('已添加附件', 'Attached files')}>
        {files.map((file, index) => {
          const tooltip = `${file.path}\n[${file.mode_desc}]`
          const removeLabel = `${tr('移除附件', 'Remove attachment')}: ${file.name}`
          const previewLabel = `${file.is_image ? tr('预览图片', 'Preview image') : tr('预览文件', 'Preview file')}: ${file.name}`

          if (file.is_image) {
            return (
              <div key={`${file.path}-${index}`} className="pix-attach-img-card" role="listitem" title={tooltip}>
                <button
                  type="button"
                  className="pix-attach-img-trigger"
                  onClick={() => setLightboxPath(file.path)}
                  aria-label={previewLabel}
                >
                  {file.preview_url ? (
                    <img src={file.preview_url} alt={file.name} />
                  ) : (
                    <span className="pix-attach-img-fallback" aria-hidden="true">
                      <ImageIcon size={22} />
                    </span>
                  )}
                </button>
                <button
                  type="button"
                  className="pix-attach-img-preview"
                  onClick={() => setLightboxPath(file.path)}
                  title={previewLabel}
                  aria-label={previewLabel}
                >
                  <Eye size={11} aria-hidden="true" />
                </button>
                <button
                  type="button"
                  className="pix-attach-img-remove"
                  onClick={() => onRemove(index)}
                  title={removeLabel}
                  aria-label={removeLabel}
                >
                  <X size={11} aria-hidden="true" />
                </button>
              </div>
            )
          }

          return (
            <div key={`${file.path}-${index}`} className="pix-attach-chip" role="listitem" title={tooltip}>
              <button
                type="button"
                className="pix-attach-chip-main"
                onClick={() => setPreviewFile(file)}
                title={previewLabel}
              >
                <span className="pix-attach-chip-icon">
                  <AttachmentFileIcon file={file} />
                </span>
                <span className="pix-attach-chip-name">{file.name}</span>
                {file.badge && <span className="pix-attach-chip-badge">{file.badge}</span>}
              </button>
              <button
                type="button"
                className="pix-attach-chip-preview"
                onClick={() => setPreviewFile(file)}
                title={tr('预览', 'Preview')}
                aria-label={previewLabel}
              >
                <Eye size={12} aria-hidden="true" />
              </button>
              <button
                type="button"
                className="pix-attach-chip-remove"
                onClick={() => onRemove(index)}
                title={removeLabel}
                aria-label={removeLabel}
              >
                <X size={12} aria-hidden="true" />
              </button>
            </div>
          )
        })}
      </div>

      {activeLightboxIndex >= 0 && (
        <ImageLightboxModal
          items={imageItems}
          index={activeLightboxIndex}
          onIndexChange={next => setLightboxPath(imageItems[next]?.id ?? null)}
          onClose={() => setLightboxPath(null)}
        />
      )}

      {previewFile && (
        <PixDialog title={previewFile.name} onClose={() => setPreviewFile(null)}>
          <div className="pix-attach-file-preview">
            <div className="pix-attach-lightbox-meta">
              <button
                type="button"
                className="pix-attach-path-copy"
                title={tr('点击复制路径', 'Click to copy path') + `\n${previewFile.path}`}
                onClick={() => {
                  void copyToClipboard(previewFile.path).then(ok => {
                    if (ok) {
                      setCopiedPath(true)
                      window.setTimeout(() => setCopiedPath(false), 1600)
                    }
                  })
                }}
              >
                <span className="pix-attach-lightbox-path">{previewFile.path}</span>
                {copiedPath ? <Check size={13} className="pix-attach-copied-icon" /> : <Copy size={13} />}
              </button>
              <div className="pix-attach-lightbox-tags">
                {previewFile.size > 0 && (
                  <span className="pix-attach-lightbox-size">{formatFileSize(previewFile.size)}</span>
                )}
                {previewFile.mode_desc && <span className="pix-attach-chip-badge">{previewFile.mode_desc}</span>}
              </div>
            </div>

            {previewState.loading && (
              <div className="pix-attach-preview-status">
                <Loader2 size={15} className="spin" />
                <span>{tr('正在加载预览', 'Loading preview')}</span>
              </div>
            )}

            {!previewState.loading && previewState.error && (
              <p className="pix-attach-preview-error" role="alert">{previewState.error}</p>
            )}

            {!previewState.loading && previewState.data && (
              <>
                {previewState.data.kind === 'text' && (
                  <div className="pix-attach-text-wrap">
                    <div className="pix-attach-text-bar">
                      <span className="pix-attach-lightbox-size">
                        {previewState.data.truncated
                          ? tr('仅展示前 256 KB 预览内容', 'Showing first 256 KB preview')
                          : tr('文件内容预览', 'File content preview')}
                      </span>
                      <button
                        type="button"
                        className="dsw-btn-secondary pix-attach-copy-btn"
                        onClick={() => {
                          void copyToClipboard(previewState.data?.content || '').then(ok => {
                            if (ok) {
                              setCopiedText(true)
                              window.setTimeout(() => setCopiedText(false), 1600)
                            }
                          })
                        }}
                      >
                        {copiedText ? <Check size={12} /> : <Copy size={12} />}
                        <span>{copiedText ? tr('已复制', 'Copied') : tr('复制内容', 'Copy text')}</span>
                      </button>
                    </div>
                    <pre className="pix-attach-text-pre">{previewState.data.content || tr('（空文件）', '(Empty file)')}</pre>
                  </div>
                )}

                {previewState.data.kind === 'image' && previewState.data.media_url && (
                  <div className="pix-attach-lightbox-stage">
                    <img className="pix-attach-lightbox-img" src={previewState.data.media_url} alt={previewFile.name} />
                  </div>
                )}

                {previewState.data.kind === 'video' && previewState.data.media_url && (
                  <div className="pix-attach-media-wrap">
                    <video className="pix-attach-video" controls src={previewState.data.media_url} />
                  </div>
                )}

                {previewState.data.kind === 'audio' && previewState.data.media_url && (
                  <div className="pix-attach-media-wrap">
                    <audio className="pix-attach-audio" controls src={previewState.data.media_url} />
                  </div>
                )}

                {previewState.data.kind === 'binary' && (
                  <div className="pix-attach-binary-card">
                    <AttachmentFileIcon file={previewFile} />
                    <div>
                      <strong>{previewFile.name}</strong>
                      <p className="dsw-muted">
                        {tr('此文件为二进制格式，暂不支持直接文本预览。发送后将按', 'Binary file cannot be rendered as plain text. On send it uses')}{' '}
                        <code>{previewFile.mode_desc || previewFile.mime}</code>
                      </p>
                    </div>
                  </div>
                )}
              </>
            )}
          </div>
        </PixDialog>
      )}
    </>
  )
}
