import { useEffect, useRef, useState } from 'react'
import { Archive, HardDrive, FolderOpen, History, LogOut, Plus, Info, ExternalLink, PackageOpen, RefreshCcw, Sparkles } from 'lucide-react'
import { tr } from '../i18n'
import './DesktopTitleBar.css'

const files = [
  { command: 'new', label: '新建无工程对话', key: 'Ctrl+N', icon: Plus },
  { command: 'choose-folder', label: '添加工程文件夹', key: 'Ctrl+O', icon: FolderOpen },
  { command: 'archived', label: '已归档对话', key: '', icon: Archive },
  { command: 'quit', label: '退出 Pix-H', key: '', icon: LogOut },
]
const help = [
  { command: 'wizard', label: '安装 / 配置向导', key: '', icon: Sparkles },
  { command: 'changelog', label: 'Pix-H 更新日志', key: 'Ctrl+Shift+H', icon: History },
  { command: 'update-station', label: '检查更新 (局域网)', key: '', icon: RefreshCcw },
  { command: 'pi-update', label: '检查 Pi CLI 更新', key: '', icon: RefreshCcw },
  { command: 'migration', label: '打包 / 迁移本地数据', key: '', icon: PackageOpen },
  { command: 'workstation', label: '工作站迁移与重建', key: '', icon: HardDrive },
  { command: 'releases', label: 'Pix-H 更新与发布记录', key: '', icon: ExternalLink },
  { command: 'about', label: '关于 Pix-H', key: '', icon: Info },
]

const brandLabels: Record<string, string> = {
  '工作站迁移与重建': 'Migrate & rebuild workstation',
  '退出 Pix-H': 'Quit Pix-H', 'Pix-H 更新日志': 'Pix-H changelog',
  'Pix-H 更新与发布记录': 'Pix-H releases', '关于 Pix-H': 'About Pix-H',
}

type Menu = 'file' | 'help'
const shortcuts: Record<string, string> = {
  n: 'new', o: 'choose-folder', l: 'auth', m: 'model-select', k: 'focus-search', b: 'toggle-sidebar',
}

export function DesktopTitleBar({ onCommand, desktop = true }: { onCommand: (command: string) => void; desktop?: boolean }) {
  const [menu, setMenu] = useState<Menu | null>(null)
  const ref = useRef<HTMLElement | null>(null)
  const current = useRef(onCommand)
  current.current = onCommand

  useEffect(() => {
    const closeOutside = (event: PointerEvent) => {
      if (!ref.current?.contains(event.target as Node)) setMenu(null)
    }
    const keyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || event.repeat) return
      const key = event.key.toLowerCase()
      if (key === 'escape') { setMenu(null); return }
      if (document.querySelector('dialog[open]')) return
      if (event.altKey && !event.ctrlKey && !event.metaKey && !event.shiftKey) {
        const actions: Record<string, () => void> = {
          f: () => setMenu(prev => prev === 'file' ? null : 'file'), h: () => setMenu(prev => prev === 'help' ? null : 'help'),
          s: () => current.current('desktop-settings'), a: () => current.current('advanced'),
        }
        if (actions[key]) { event.preventDefault(); actions[key]() }
      } else if ((event.ctrlKey || event.metaKey) && !event.altKey) {
        const action = event.shiftKey
          ? ({ t: 'theme', l: 'language', h: 'changelog' } as Record<string, string>)[key]
          : shortcuts[key]
        if (action) { event.preventDefault(); setMenu(null); current.current(action) }
      }
    }
    document.addEventListener('pointerdown', closeOutside)
    window.addEventListener('keydown', keyDown)
    return () => { document.removeEventListener('pointerdown', closeOutside); window.removeEventListener('keydown', keyDown) }
  }, [])

  function run(command: string) { setMenu(null); onCommand(command) }
  function popup(id: Menu, label: string, items: typeof files) {
    return <div className="desktop-menu-slot">
      <button type="button" aria-expanded={menu === id} onClick={() => setMenu(prev => prev === id ? null : id)}>{tr(label)}</button>
      {menu === id && <div className="desktop-menu-popup" aria-label={tr(label)}>
        {items.map(({ command, label: text, key, icon: Icon }) => <button type="button" key={command} onClick={() => run(command)}>
          <Icon size={14}/><span>{tr(text, brandLabels[text])}</span>{key && <kbd>{key}</kbd>}
        </button>)}
      </div>}
    </div>
  }
  return <header className="desktop-titlebar" ref={ref} aria-label={tr('Pix-H 菜单栏', 'Pix-H menu bar')}>
    <img className="desktop-title-icon" src={new URL('../../../assets/pix.png', import.meta.url).href} alt=""/>
    <strong className="desktop-title-brand">Pix-H</strong>
    <nav className="desktop-menubar">
      {popup('file', '文件', desktop ? files : files.filter(item => item.command === 'new'))}
      <button type="button" onClick={() => run('desktop-settings')}>{tr('设置')}</button>
      <button type="button" onClick={() => run('advanced')}>{tr('高级')}</button>
      {popup('help', '帮助', desktop && window.pixDesktop?.workstation ? help : help.filter(item => item.command !== 'workstation'))}
    </nav>
  </header>
}
