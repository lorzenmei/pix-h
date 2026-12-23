import React, { useEffect } from 'react'
import {
  AlertTriangle, Check, ChevronRight, GitBranch, GitCommitHorizontal, Loader2, RefreshCw,
  RotateCcw, Sparkles, Undo2, Upload, X,
} from 'lucide-react'
import { tr } from '../../i18n'
import { PixDialog } from '../PixDialog'
import { changeCode, changeTone, shortDate, useGitWindow, type GitChange } from './useGitWindow'
import { GitDiff } from './GitDiff'
import '../../styles/git-window.css'

function ChangeGroup({ title, files, git, name }: {
  title: string; files: GitChange[]; git: ReturnType<typeof useGitWindow>; name: string
}) {
  const [expanded, setExpanded] = React.useState(true)
  const count = files.reduce((sum, file) => sum + Number(git.selected.has(file.path)), 0)
  if (!files.length) return null
  const listId = `gitw-${name}`
  return <section className="gitw-group" aria-label={title}>
    <div className="gitw-group-head">
      <button type="button" className="gitw-fold" aria-label={title} aria-expanded={expanded}
        aria-controls={listId} onClick={() => setExpanded(!expanded)}><ChevronRight size={14}/></button>
      <input type="checkbox" checked={count === files.length} disabled={!!git.busy}
        aria-label={`${tr('全选', 'Select all')}: ${title}`}
        ref={node => { if (node) node.indeterminate = count > 0 && count < files.length }}
        onChange={event => git.selectGroup(files, event.target.checked)}/>
      <button type="button" className="gitw-group-label" aria-expanded={expanded} aria-controls={listId}
        onClick={() => setExpanded(!expanded)}>
        <span>{title}</span><small>{count}/{files.length}</small>
      </button>
    </div>
    <ul id={listId} hidden={!expanded} className="gitw-change-list">
      {expanded && files.map(c => (
        <li key={c.path} className={`gitw-change ${git.active === c.path ? 'active' : ''}`}>
          <input type="checkbox" checked={git.selected.has(c.path)} aria-label={c.path}
            disabled={!!git.busy} onChange={() => git.toggle(c.path)} />
          <button type="button" className="gitw-file" title={c.orig ? `${c.orig} → ${c.path}` : c.path}
            onClick={() => void git.loadDiff(c.path)}>
            <span className={`gitw-code ${changeTone(c)}`}>{changeCode(c)}</span>
            <span className="gitw-path"><bdi>{c.path}</bdi></span>
          </button>
        </li>
      ))}
    </ul>
  </section>
}

export function GitWindow({ project }: { project: string }) {
  const g = useGitWindow(project)
  const { status, commits, selected, active, diff, message, busy, aiLog, aiAsk } = g
  const repoName = g.repoName

  return (
    <div className="gitw-root">
      <header className="gitw-header">
        <span className="gitw-repo"><GitBranch size={16} /><strong>{repoName}</strong></span>
        <span className="gitw-branch">{status?.branch || 'HEAD'}</span>
        {status?.upstream && <span className="gitw-upstream">{status.upstream}</span>}
        {!!status?.ahead && <span className="gitw-ahead" title={tr('领先上游的提交', 'Commits ahead')}>↑{status.ahead}</span>}
        {!!status?.behind && <span className="gitw-behind" title={tr('落后上游的提交', 'Commits behind')}>↓{status.behind}</span>}
        {status?.diverged && <span className="gitw-warn"><AlertTriangle size={12} />{tr('已分叉', 'Diverged')}</span>}
        <span className="gitw-grow" />
        <button type="button" className="gitw-icon-btn" title={tr('刷新', 'Refresh')} onClick={() => void g.refresh()}>
          <RefreshCw size={14} />
        </button>
      </header>

      <div className="gitw-grid">
        <section className="gitw-changes" aria-label={tr('变更', 'Changes')}>
          <div className="gitw-list-head">
            <span>{tr('变更', 'Changes')} · {tr('已选', 'Selected')} {selected.size}/{status?.changes.length || 0}</span>
            <span className="gitw-grow" />
            <button type="button" className="gitw-mini" disabled={!!busy || !selected.size}
              onClick={() => void g.stageSelected(true)}>{tr('暂存', 'Stage')}</button>
            <button type="button" className="gitw-mini" disabled={!!busy || !selected.size}
              onClick={() => void g.stageSelected(false)}>{tr('取消暂存', 'Unstage')}</button>
          </div>
          <div className="gitw-groups">
            <ChangeGroup name="tracked" git={g} files={g.groups.tracked} title={tr('更改', 'Changes')} />
            <ChangeGroup name="untracked" git={g} files={g.groups.untracked} title={tr('未进行版本管理的文件', 'Unversioned files')} />
          </div>
          {status?.clean && <p className="gitw-empty">{tr('工作区干净，没有未提交改动。', 'Working tree clean.')}</p>}
        </section>

        <section className="gitw-diff" aria-label={tr('差异', 'Diff')}>
          <div className="gitw-pane-head">{active || tr('差异', 'Diff')}</div>
          <GitDiff key={active} text={diff || tr('选择左侧文件查看差异。', 'Select a file to view its diff.')} />
        </section>

        <aside className="gitw-side">
          <div className="gitw-tabs">
            <button type="button" className={g.tab === 'history' ? 'active' : ''} onClick={() => g.setTab('history')}>
              <GitCommitHorizontal size={13} />{tr('历史', 'History')}
            </button>
            <button type="button" className={g.tab === 'branches' ? 'active' : ''} onClick={() => g.setTab('branches')}>
              <GitBranch size={13} />{tr('分支', 'Branches')}
            </button>
          </div>

          {g.tab === 'history' ? (
            <div className="gitw-history">
              <div className="gitw-list-head">
                <span>{tr('最近提交', 'Recent commits')}</span>
                <span className="gitw-grow" />
                <button type="button" className="gitw-mini warn" disabled={!!busy} onClick={g.undoLast}>
                  <Undo2 size={12} />{tr('撤销提交', 'Undo commit')}
                </button>
              </div>
              <ul className="gitw-commit-list">
                {commits.map(c => (
                  <li key={c.hash} className="gitw-commit">
                    <div className="gitw-commit-top">
                      <code>{c.short}</code>
                      <span className="gitw-commit-subject" title={c.subject}>{c.subject}</span>
                    </div>
                    <div className="gitw-commit-meta">
                      <span>{c.author}</span>
                      <span>{shortDate(c.date)}</span>
                      {c.refs && <span className="gitw-refs">{c.refs}</span>}
                      <span className="gitw-grow" />
                      <button type="button" className="gitw-mini" disabled={!!busy} onClick={() => g.revert(c)}>
                        <RotateCcw size={11} />{tr('回滚', 'Revert')}
                      </button>
                    </div>
                  </li>
                ))}
                {!commits.length && <li className="gitw-empty">{tr('还没有提交记录。', 'No commits yet.')}</li>}
              </ul>
            </div>
          ) : (
            <div className="gitw-branches">
              <input className="gitw-input" value={g.branchQuery} placeholder={tr('搜索分支', 'Search branches')}
                onChange={e => g.setBranchQuery(e.target.value)} />
              <ul className="gitw-branch-list">
                {g.visibleBranches.map(b => {
                  const isCurrent = b === status?.branch
                  const isLocal = !!status?.local_branches.includes(b)
                  return (
                    <li key={b} className={`gitw-branch-item ${isCurrent ? 'current' : ''}`}>
                      {isCurrent ? <Check size={12} /> : <GitBranch size={12} />}
                      <span className="gitw-path">{b}</span>
                      {!isLocal && <span className="gitw-remote-tag">{tr('远程', 'remote')}</span>}
                      {!isCurrent && isLocal && (
                        <button type="button" className="gitw-mini" disabled={!!busy} onClick={() => void g.switchBranch(b)}>
                          {tr('切换', 'Switch')}
                        </button>
                      )}
                    </li>
                  )
                })}
                {!g.visibleBranches.length && <li className="gitw-empty">{tr('没有匹配的分支。', 'No matching branches.')}</li>}
              </ul>
            </div>
          )}
        </aside>
      </div>

      <footer className="gitw-commitbar">
        <textarea className="gitw-message" value={message} placeholder={tr('提交说明（Ctrl+Enter 提交）', 'Commit message (Ctrl+Enter)')}
          onChange={e => g.setMessage(e.target.value)}
          onKeyDown={e => { if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') { e.preventDefault(); void g.commit(false) } }} />
        <div className="gitw-commit-actions">
          <button type="button" className="gitw-btn primary" disabled={!!busy || !selected.size} onClick={() => void g.commit(false)}>
            {busy === 'commit' ? <Loader2 size={13} className="spin" /> : <GitCommitHorizontal size={13} />}{tr('提交', 'Commit')}
          </button>
          <button type="button" className="gitw-btn" disabled={!!busy || !selected.size} onClick={() => void g.commit(true)}>
            <Upload size={13} />{tr('提交并推送', 'Commit & Push')}
          </button>
          <span className="gitw-grow" />
          <button type="button" className="gitw-btn" disabled={!!busy || !status} onClick={g.openPush}>
            <Upload size={13} />{tr('手动推送', 'Manual push')}
          </button>
          <button type="button" className="gitw-btn ai" disabled={!!busy || !status} onClick={g.startAi}
            title={tr('为已勾选的文件生成提交说明，确认后再提交并推送。', 'Draft a message for checked files before committing and pushing.')}>
            <Sparkles size={13} />{tr('AI 推送', 'AI push')}
          </button>
        </div>
      </footer>

      {g.info && <div className="gitw-toast ok">{g.info}<button type="button" onClick={() => g.setInfo('')}><X size={12} /></button></div>}
      {g.error && <div className="gitw-toast error">{g.error}<button type="button" onClick={() => g.setError('')}><X size={12} /></button></div>}

      {g.confirmBox && (
        <PixDialog title={g.confirmBox.title} onClose={() => g.setConfirmBox(null)}>
          <p className="gitw-pre">{g.confirmBox.body}</p>
          <div className="gitw-dialog-actions">
            <button type="button" className="gitw-btn" onClick={() => g.setConfirmBox(null)}>{tr('取消', 'Cancel')}</button>
            <button type="button" className={`gitw-btn ${g.confirmBox.danger ? 'danger' : 'primary'}`} onClick={g.confirmBox.run}>
              {tr('确定', 'Confirm')}
            </button>
          </div>
        </PixDialog>
      )}

      {g.pushOpen && (
        <PixDialog title={tr('推送预览', 'Push preview')} onClose={() => g.setPushOpen(false)}>
          <div className="gitw-form">
            <label>{tr('远程仓库', 'Remote')}
              <select className="gitw-input" value={g.pushRemote} onChange={e => g.setPushRemote(e.target.value)}>
                {(status?.remotes || []).map(r => <option key={r} value={r}>{r}{status?.remote_urls?.[r] ? ` · ${status.remote_urls[r]}` : ''}</option>)}
              </select>
            </label>
            <label>{tr('目标分支', 'Target branch')}
              <input className="gitw-input" value={g.pushBranch} onChange={e => g.setPushBranch(e.target.value)} />
            </label>
            <label className="gitw-check">
              <input type="checkbox" checked={g.pushSetUpstream} onChange={e => g.setPushSetUpstream(e.target.checked)} />
              {tr('建立上游关联（-u）', 'Set upstream (-u)')}
            </label>
          </div>
          {status?.behind ? (
            <p className="gitw-warnbox"><AlertTriangle size={13} />{tr('远程分支有新的提交，直接推送会被拒绝；请先拉取/合并。', 'The remote has new commits; push will be rejected until you pull/merge.')}</p>
          ) : null}
          <div className="gitw-pane-head">
            {status?.upstream ? `${tr('待推送提交', 'Commits to push')} (${status.ahead})` : tr('首次推送（尚未建立上游）', 'First push (no upstream)')}
          </div>
          <p className="gitw-muted">{tr('推送会发送当前分支的待推送提交，不会加入未提交的文件。', 'Push publishes pending commits on this branch, not uncommitted files.')}</p>
          <ul className="gitw-pending">
            {(status?.pending_commits || []).map(c => (
              <li key={c.hash}><code>{c.short}</code><span>{c.subject}</span></li>
            ))}
            {!status?.pending_commits?.length && <li className="gitw-empty">{tr('没有待推送的新提交。', 'Nothing to push.')}</li>}
          </ul>
          {g.pushOutput && <pre className="gitw-output">{g.pushOutput}</pre>}
          <div className="gitw-dialog-actions">
            <button type="button" className="gitw-btn" onClick={() => g.setPushOpen(false)}>{tr('关闭', 'Close')}</button>
            <button type="button" className="gitw-btn primary" disabled={!!busy} onClick={() => void g.doPush()}>
              {busy === 'push' ? <Loader2 size={13} className="spin" /> : <Upload size={13} />}{tr('推送', 'Push')}
            </button>
          </div>
        </PixDialog>
      )}

      {g.aiOpen && (
        <PixDialog title={tr('AI 推送 · Git 子代理', 'AI push · Git subagent')} onClose={g.closeAi}>
          <div className="gitw-ai-head">
            <span className={`gitw-ai-state ${g.aiState}`}>{
              g.aiState === 'connecting' ? tr('正在启动子代理…', 'Starting subagent…')
                : g.aiState === 'running' ? tr('子代理正在执行', 'Subagent running')
                  : g.aiState === 'done' ? tr('已完成', 'Done')
                    : g.aiState === 'error' ? tr('失败', 'Failed') : tr('空闲', 'Idle')
            }</span>
            <span className="gitw-muted">{tr('AI 只根据已勾选的文件拟写说明，不会自动暂存或提交。请核对后再提交并推送。', 'AI drafts a message for checked files only. Review before committing and pushing.')}</span>
          </div>
          <div className="gitw-ai-log" ref={g.aiLogRef}>
            {aiLog.map((line, i) => (
              <div key={i} className={`gitw-ai-line ${line.kind}`}>{line.text}</div>
            ))}
            {!aiLog.length && <div className="gitw-muted">{tr('等待子代理输出…', 'Waiting for the subagent…')}</div>}
          </div>
          {aiAsk && (
            <div className="gitw-ai-ask">
              <strong>{aiAsk.title}</strong>
              {aiAsk.options?.length ? (
                <div className="gitw-ai-options">
                  {aiAsk.options.map((o, i) => (
                    <button key={i} type="button" className="gitw-btn"
                      onClick={() => g.answerAi({ value: o.value ?? o.label ?? String(i) })}>{o.label ?? o.value ?? i}</button>
                  ))}
                </div>
              ) : aiAsk.method === 'confirm' ? (
                <div className="gitw-dialog-actions">
                  <button type="button" className="gitw-btn" onClick={() => g.answerAi({ confirmed: false, cancelled: true })}>{tr('取消', 'Cancel')}</button>
                  <button type="button" className="gitw-btn primary" onClick={() => g.answerAi({ confirmed: true })}>{tr('确认', 'Confirm')}</button>
                </div>
              ) : (
                <div className="gitw-ai-options">
                  <input className="gitw-input" value={g.aiAnswer} onChange={e => g.setAiAnswer(e.target.value)} autoFocus />
                  <button type="button" className="gitw-btn primary" onClick={() => g.answerAi({ value: g.aiAnswer })}>{tr('提交', 'Submit')}</button>
                </div>
              )}
            </div>
          )}
          <div className="gitw-dialog-actions">
            {g.aiState === 'running' || g.aiState === 'connecting'
              ? <button type="button" className="gitw-btn danger" onClick={g.stopAi}>{tr('停止', 'Stop')}</button>
              : <button type="button" className="gitw-btn" onClick={g.startAi}>{tr('重新开始', 'Restart')}</button>}
            <button type="button" className="gitw-btn primary" onClick={g.closeAi}>{tr('关闭', 'Close')}</button>
          </div>
        </PixDialog>
      )}
    </div>
  )
}

export function GitWindowApp() {
  const project = new URLSearchParams(location.search).get('project') || ''
  useEffect(() => {
    document.body.dataset.pixProject = project
    document.body.classList.add('gitw-body')
    const name = project.replace(/[\\/]+$/, '').split(/[\\/]/).pop()
    document.title = `Git${name ? ' · ' + name : ''}`
    return () => { document.body.classList.remove('gitw-body') }
  }, [project])
  if (!project) {
    return <div className="gitw-root"><div className="gitw-empty">{tr('缺少工程参数，请从对话页的 Git 按钮重新打开。', 'Missing project argument. Reopen from the chat Git button.')}</div></div>
  }
  return <GitWindow project={project} />
}
