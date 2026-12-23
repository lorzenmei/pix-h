import { useState } from 'react'
import { PixDialog } from './PixDialog'

type Question = { id:string; method:string; title?:string; message?:string; options?:string[]; placeholder?:string; prefill?:string }
export function InteractionDialog({question:q, answer}:{question:Question; answer:(a:Record<string, unknown>)=>void}) {
  const [value,setValue] = useState(q.prefill || '')
  const cancel = () => answer({cancelled:true})
  return <PixDialog title={q.title || 'Pix 请求确认'} onClose={cancel}>
    {q.message && <p>{q.message}</p>}
    {q.method === 'select' && (q.options || []).map((o,i) => <button key={i} className="side-action" onClick={() => answer({value:o})}>{o}</button>)}
    {q.method === 'input' && <input className="dsw-input" aria-label={q.title || '输入'} placeholder={q.placeholder} value={value} onChange={e=>setValue(e.target.value)}/>}
    {q.method === 'editor' && <textarea className="dsw-textarea" rows={8} value={value} onChange={e=>setValue(e.target.value)}/>}
    <footer className="dsw-row-gap" style={{justifyContent:'flex-end',marginTop:16}}>
      <button className="dsw-btn-secondary" onClick={cancel}>取消</button>
      {q.method !== 'select' && <button className="dsw-btn-primary" onClick={()=>answer(q.method==='confirm'?{confirmed:true}:{value})}>{q.method==='confirm'?'允许':'确定'}</button>}
    </footer>
  </PixDialog>
}
