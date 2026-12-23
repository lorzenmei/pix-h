import {useSyncExternalStore} from 'react'
import {apiGet,apiPost} from './api/client'
let lang='zh', dictionary:Record<string,string>={}
const subs=new Set<()=>void>()
function apply(r:{lang:string;dictionary:Record<string,string>}){ lang=r.lang; dictionary=r.dictionary; document.documentElement.lang=lang; subs.forEach(cb=>cb()) }
export async function initLanguage(){ apply(await apiGet('/api/language')) }
export async function toggleLanguage(){ apply(await apiPost('/api/language',{lang:lang==='zh'?'en':'zh'})) }
export function tr(s:string,en?:string){return lang==='en'?(dictionary[s]??en??s):s}
export function useLanguage(){return useSyncExternalStore(cb=>{subs.add(cb);return ()=>subs.delete(cb)},()=>lang,()=>lang)}
