// Pix native interactive port of dsh-pet (蓝色大肥鱼桌宠). No upstream runtime is loaded.
export function apply(ctx: any) {
  const { React, icons, storage, ui } = ctx
  const { useEffect, useMemo, useRef, useState } = React
  const { Sparkles, MessageSquare, Zap, Clock, RefreshCw, Play, Settings } = icons

  const STORAGE_KEY = 'dsh_pet_state_v2'
  const STYLE_ID = 'pix-dsh-pet-style'

  const IDLE_WHISPERS = [
    '咕噜咕噜… 今天也要写优雅的代码呀。',
    '压力一只蓝色大肥鱼？别催啦，已经在拼命思考了！',
    '魔方只差最后一面了，先歇会儿吃口小鱼干！',
    '你忙你的，我就在旁边溜达顺便盯紧余额钱包。',
    '呼噜… 肚子有点空，右键可以投喂小零食哦~',
    '听说把 Bug 喂给蓝胖鱼，编译就能一次过！',
    '可以按住我拖着走，或者轻轻甩我一下（别太用力！）',
  ]
  const POKE_LINES = [
    '蹭蹭~ 摸头最舒服啦，鲸尾都要摇成螺旋桨了！',
    '咕噜~ 心情值飙升！',
    '嘿嘿，别挠耳鳍啦，好痒呀！',
    '鱼鱼开心得直冒泡泡~',
  ]
  const MULTI_POKE_LINES = [
    '压力一只蓝色大肥鱼？！别连戳啦，要哭出来了！',
    '别戳啦别戳啦，再戳我就去打盹不干活了！',
  ]
  const THROW_LINES = [
    '哇啊啊——女仆发带都要飞掉啦！',
    '压力一只蓝色大肥鱼？快接住我呀！',
    '哐当！甩完记得赔两包小鱼干！',
    '晕乎乎… 刚才是不是撞到屏幕边了？',
  ]
  const SLEEP_REFUSE = [
    'Zzz… 别吵，蓝胖鱼正在梦里解 Bug…',
    '呼噜… 让我再睡五分钟，右键点「叫醒」再叫我…',
    '唔… 睡着了听不见听不见…',
  ]
  const SNACKS: Record<string, { label: string; hunger: number; mood: number; line: string }> = {
    fish: { label: '小鱼干', hunger: 18, mood: 8, line: '啊呜！脆脆小鱼干真香，饱腹 +18！' },
    coffee: { label: '冰美式', hunger: 8, mood: 14, line: '吨吨吨！冰美式续命成功，精神百倍！' },
    taiyaki: { label: '鲷鱼烧', hunger: 22, mood: 12, line: '唔姆~ 吃鲷鱼烧算不算同类相食…算了真香！' },
  }

  type PetAction = 'idle' | 'walk' | 'cube' | 'eat' | 'sleep' | 'happy' | 'dizzy' | 'drag' | 'busy'
  interface PetState {
    hunger: number
    mood: number
    visible: boolean
    autoWalk: boolean
    physics: boolean
    scale: number
    rx: number
    ry: number
    snacksFed: number
    pokes: number
    throws: number
  }
  const DEFAULTS: PetState = {
    hunger: 82,
    mood: 88,
    visible: true,
    autoWalk: true,
    physics: true,
    scale: 1,
    rx: 0.88,
    ry: 0.82,
    snacksFed: 0,
    pokes: 0,
    throws: 0,
  }

  let state: PetState = { ...DEFAULTS }
  let runtimeAction: PetAction = 'idle'
  let runtimeBubble = '咕噜~ 蓝胖鱼上线！拖我、戳我或右键互动~'
  let bubbleUntil = Date.now() + 7000
  let actionTimer: any = null
  let saveTimer: any = null
  const listeners = new Set<() => void>()
  const cmdListeners = new Set<(cmd: string, arg?: any) => void>()

  const pick = (arr: string[]) => arr[Math.floor(Math.random() * arr.length)]
  const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, v))
  const emit = () => { listeners.forEach(fn => { try { fn() } catch { /* ignore */ } }) }
  const dispatchCmd = (cmd: string, arg?: any) => { cmdListeners.forEach(fn => { try { fn(cmd, arg) } catch { /* ignore */ } }) }

  function persistSoon() {
    if (saveTimer) clearTimeout(saveTimer)
    saveTimer = setTimeout(() => {
      saveTimer = null
      storage?.set?.(STORAGE_KEY, state).catch(() => {})
    }, 350)
  }

  function updateState(patch: Partial<PetState>) {
    state = { ...state, ...patch }
    emit()
    persistSoon()
  }

  function say(text: string, ms = 6500) {
    runtimeBubble = text
    bubbleUntil = Date.now() + ms
    emit()
  }

  function setTimedAction(next: PetAction, durationMs = 0) {
    if (actionTimer) { clearTimeout(actionTimer); actionTimer = null }
    runtimeAction = next
    emit()
    if (durationMs > 0) {
      actionTimer = setTimeout(() => {
        actionTimer = null
        if (runtimeAction === next) {
          runtimeAction = 'idle'
          emit()
        }
      }, durationMs)
    }
  }

  function feedSnack(kind = 'fish') {
    const item = SNACKS[kind] || SNACKS.fish
    if (runtimeAction === 'sleep') {
      say(pick(SLEEP_REFUSE), 4500)
      return false
    }
    updateState({
      hunger: clamp(state.hunger + item.hunger, 0, 100),
      mood: clamp(state.mood + item.mood, 0, 100),
      snacksFed: state.snacksFed + 1,
    })
    setTimedAction('eat', 2600)
    say(item.line, 5500)
    dispatchCmd('burst', '🍪')
    return true
  }

  function playCube() {
    if (runtimeAction === 'sleep') { say(pick(SLEEP_REFUSE), 4500); return false }
    updateState({ mood: clamp(state.mood + 6, 0, 100) })
    setTimedAction('cube', 5500)
    say('咔嗒咔嗒… 正在还原三阶魔方，别打扰鱼！', 5500)
    dispatchCmd('burst', '🎲')
    return true
  }

  function toggleSleep() {
    if (runtimeAction === 'sleep') {
      setTimedAction('happy', 1800)
      say('伸个大懒腰！睡醒啦，继续陪你写代码~', 5000)
      dispatchCmd('burst', '✨')
    } else {
      dispatchCmd('stopMotion')
      setTimedAction('sleep', 0)
      say('Zzz… 蓝胖鱼打个盹，有事右键叫醒我。', 5500)
    }
  }

  function triggerWalk() {
    if (runtimeAction === 'sleep') { say(pick(SLEEP_REFUSE), 4500); return false }
    dispatchCmd('walk')
    say('游出去溜达两圈，活动活动鱼尾~', 4000)
    return true
  }

  function resetCorner() {
    dispatchCmd('stopMotion')
    updateState({ rx: 0.88, ry: 0.82, visible: true })
    dispatchCmd('snap')
    say('咻——已游回右下角待命！', 4000)
  }

  function handleTalk(raw: string, remote?: any) {
    const text = raw.trim()
    if (!text) return
    if (text.startsWith('/') && remote?.fillComposer) {
      remote.fillComposer(text)
      say(`已把命令「${text.slice(0, 20)}」塞进输入框啦！`, 5000)
      return
    }
    if (/累|困|烦|难|bug/i.test(text)) {
      updateState({ mood: clamp(state.mood + 5, 0, 100) })
      setTimedAction('happy', 2200)
      say('摸摸头~ 别急，喝口水歇会儿，咱们慢慢把 Bug 啃掉！', 6500)
      dispatchCmd('burst', '💙')
      return
    }
    if (/吃|饿|鱼干|奶茶|咖啡/.test(text)) {
      feedSnack(text.includes('咖啡') ? 'coffee' : text.includes('烧') ? 'taiyaki' : 'fish')
      return
    }
    if (/睡|晚安/.test(text)) {
      if (runtimeAction !== 'sleep') toggleSleep()
      return
    }
    updateState({ mood: clamp(state.mood + 4, 0, 100) })
    setTimedAction('happy', 2000)
    say(`咕噜！收到「${text.slice(0, 22)}${text.length > 22 ? '…' : ''}」，蓝胖鱼记在小本本上啦~`, 6500)
    dispatchCmd('burst', '💬')
  }

  // Hydrate persisted state once
  storage?.get?.(STORAGE_KEY).then((saved: any) => {
    if (!saved || typeof saved !== 'object') return
    state = {
      ...DEFAULTS,
      hunger: typeof saved.hunger === 'number' ? clamp(saved.hunger, 0, 100) : DEFAULTS.hunger,
      mood: typeof saved.mood === 'number' ? clamp(saved.mood, 0, 100) : DEFAULTS.mood,
      visible: typeof saved.visible === 'boolean' ? saved.visible : DEFAULTS.visible,
      autoWalk: typeof saved.autoWalk === 'boolean' ? saved.autoWalk : DEFAULTS.autoWalk,
      physics: typeof saved.physics === 'boolean' ? saved.physics : DEFAULTS.physics,
      scale: typeof saved.scale === 'number' ? clamp(saved.scale, 0.7, 1.4) : DEFAULTS.scale,
      rx: typeof saved.rx === 'number' ? clamp(saved.rx, 0.05, 0.95) : DEFAULTS.rx,
      ry: typeof saved.ry === 'number' ? clamp(saved.ry, 0.08, 0.92) : DEFAULTS.ry,
      snacksFed: typeof saved.snacksFed === 'number' ? saved.snacksFed : 0,
      pokes: typeof saved.pokes === 'number' ? saved.pokes : 0,
      throws: typeof saved.throws === 'number' ? saved.throws : 0,
    }
    emit()
    dispatchCmd('snap')
  }).catch(() => {})

  // Inject scoped keyframe animations
  if (!document.getElementById(STYLE_ID)) {
    const style = document.createElement('style')
    style.id = STYLE_ID
    style.textContent = `
      @keyframes pixPetFloat { 0%,100%{transform:translateY(0px)} 50%{transform:translateY(-4px)} }
      @keyframes pixPetTail { 0%,100%{transform:rotate(-5deg)} 50%{transform:rotate(11deg)} }
      @keyframes pixPetTailFast { 0%,100%{transform:rotate(-12deg)} 50%{transform:rotate(18deg)} }
      @keyframes pixPetEarL { 0%,86%,100%{transform:rotate(0deg)} 92%{transform:rotate(-7deg)} }
      @keyframes pixPetEarR { 0%,86%,100%{transform:rotate(0deg)} 92%{transform:rotate(7deg)} }
      @keyframes pixPetBlink { 0%,92%,100%{transform:scaleY(1)} 96%{transform:scaleY(0.08)} }
      @keyframes pixPetCube { 0%{transform:rotate(0deg)} 100%{transform:rotate(360deg)} }
      @keyframes pixPetZzz { 0%{opacity:0;transform:translate(0,0) scale(.8)} 40%{opacity:1} 100%{opacity:0;transform:translate(10px,-18px) scale(1.15)} }
      @keyframes pixPetQ { 0%,100%{transform:translateY(0px) rotate(-6deg)} 50%{transform:translateY(-4px) rotate(6deg)} }
      @keyframes pixPetPop { 0%{opacity:1;transform:translate(-50%,0) scale(.9)} 100%{opacity:0;transform:translate(-50%,-34px) scale(1.25)} }
      @keyframes pixPetBubbleIn { from{opacity:0;transform:translate(-50%,4px) scale(.95)} to{opacity:1;transform:translate(-50%,0) scale(1)} }
      .pix-pet-layer { position:fixed; inset:0; pointer-events:none; z-index:65; overflow:hidden; }
      .pix-pet-actor { position:fixed; left:0; top:0; pointer-events:auto; user-select:none; touch-action:none; cursor:grab; will-change:transform; }
      .pix-pet-actor.dragging { cursor:grabbing; }
      .pix-pet-body { display:block; filter:drop-shadow(0 6px 14px rgba(15,23,42,.38)); transition:transform 110ms cubic-bezier(.22,1.35,.36,1); }
      .pix-pet-float { animation:pixPetFloat 2.8s ease-in-out infinite; }
      .pix-pet-tail { transform-origin:120px 164px; animation:pixPetTail 1.6s ease-in-out infinite; }
      .pix-pet-tail.fast { animation:pixPetTailFast .34s ease-in-out infinite; }
      .pix-pet-ear-l { transform-origin:48px 88px; animation:pixPetEarL 4.4s ease-in-out infinite; }
      .pix-pet-ear-r { transform-origin:144px 88px; animation:pixPetEarR 4.4s ease-in-out infinite; }
      .pix-pet-eyes { transform-origin:96px 96px; animation:pixPetBlink 4.6s ease-in-out infinite; }
      .pix-pet-q { animation:pixPetQ 1.1s ease-in-out infinite; }
      .pix-pet-cube { transform-origin:96px 156px; animation:pixPetCube 2.2s linear infinite; }
      .pix-pet-zzz { animation:pixPetZzz 2.2s ease-out infinite; }
      .pix-pet-speech {
        position:absolute; left:50%; bottom:calc(100% + 6px); transform:translateX(-50%);
        max-width:220px; width:max-content; padding:6px 10px; border-radius:11px;
        background:var(--dsw-alias-surface); color:var(--dsw-alias-text);
        border:1px solid var(--dsw-alias-border-strong); box-shadow:0 6px 20px rgba(0,0,0,.32);
        font-size:12px; line-height:1.4; pointer-events:auto; animation:pixPetBubbleIn 160ms ease-out;
      }
      .pix-pet-burst { position:absolute; left:50%; top:0; font-size:16px; pointer-events:none; animation:pixPetPop 850ms ease-out forwards; }
      .pix-pet-menu {
        position:fixed; z-index:80; min-width:162px; padding:5px; border-radius:10px;
        background:var(--dsw-alias-surface); border:1px solid var(--dsw-alias-border-strong);
        box-shadow:0 12px 32px rgba(0,0,0,.42); display:flex; flex-direction:column; gap:2px; pointer-events:auto;
      }
      .pix-pet-menu button {
        display:flex; align-items:center; gap:7px; width:100%; padding:6px 9px; border:0; border-radius:6px;
        background:transparent; color:var(--dsw-alias-text); font:inherit; font-size:12px; text-align:left; cursor:pointer;
      }
      .pix-pet-menu button:hover { background:var(--dsw-alias-surface-hover); color:var(--dsw-alias-accent); }
      .pix-pet-menu hr { border:0; border-top:1px solid var(--dsw-alias-border); margin:3px 0; }
      .pix-pet-quickchat {
        position:absolute; left:50%; top:calc(100% + 6px); transform:translateX(-50%);
        width:210px; padding:6px; border-radius:10px; display:flex; gap:5px;
        background:var(--dsw-alias-surface); border:1px solid var(--dsw-alias-accent);
        box-shadow:0 8px 24px rgba(0,0,0,.36); pointer-events:auto;
      }
    `
    document.head.appendChild(style)
  }

  function usePetStore() {
    const [, setTick] = useState(0)
    useEffect(() => {
      const fn = () => setTick((n: number) => n + 1)
      listeners.add(fn)
      return () => { listeners.delete(fn) }
    }, [])
    return { state, action: runtimeAction, bubble: runtimeBubble, bubbleVisible: Date.now() < bubbleUntil }
  }

  function BlueFishSvg({ action, facingRight, size = 126 }: { action: PetAction; facingRight: boolean; size?: number }) {
    const fastTail = action === 'walk' || action === 'drag' || action === 'busy' || action === 'happy'
    const sleeping = action === 'sleep'
    const eating = action === 'eat'
    const stressed = action === 'dizzy' || action === 'drag'
    const happy = action === 'happy'
    const busy = action === 'busy'
    const cube = action === 'cube'
    const ink = '#1E2547'
    return (
      <svg
        width={size}
        height={Math.round(size * 1.03)}
        viewBox="0 0 192 198"
        style={{ transform: facingRight ? 'scaleX(-1)' : undefined, overflow: 'visible' }}
        aria-label="蓝色大肥鱼桌宠"
      >
        <defs>
          <linearGradient id="pixWhaleHair" x1="0" y1="0" x2="0.15" y2="1">
            <stop offset="0%" stopColor="#5D8EF2" />
            <stop offset="45%" stopColor="#3D68CE" />
            <stop offset="100%" stopColor="#264498" />
          </linearGradient>
          <linearGradient id="pixWhaleHairBack" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#4472DA" />
            <stop offset="55%" stopColor="#2F53B0" />
            <stop offset="100%" stopColor="#1F3882" />
          </linearGradient>
          <linearGradient id="pixWhaleSkin" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#FFF7F2" />
            <stop offset="72%" stopColor="#FFEBE0" />
            <stop offset="100%" stopColor="#FFDDCC" />
          </linearGradient>
          <linearGradient id="pixWhaleEye" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#16255E" />
            <stop offset="42%" stopColor="#2753BD" />
            <stop offset="78%" stopColor="#58B6FF" />
            <stop offset="100%" stopColor="#B8ECFF" />
          </linearGradient>
          <linearGradient id="pixWhaleDress" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#354B8A" />
            <stop offset="100%" stopColor="#1E2C5A" />
          </linearGradient>
          <linearGradient id="pixWhaleTail" x1="0" y1="0" x2="1" y2="0.8">
            <stop offset="0%" stopColor="#436BB8" />
            <stop offset="60%" stopColor="#2D4B94" />
            <stop offset="100%" stopColor="#213878" />
          </linearGradient>
          <linearGradient id="pixWhaleBow" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stopColor="#7DC8FF" />
            <stop offset="100%" stopColor="#3E92F0" />
          </linearGradient>
          <radialGradient id="pixWhaleBlush" cx="50%" cy="50%" r="50%">
            <stop offset="0%" stopColor="#FF88A6" stopOpacity="0.68" />
            <stop offset="65%" stopColor="#FF9EB8" stopOpacity="0.28" />
            <stop offset="100%" stopColor="#FF9EB8" stopOpacity="0" />
          </radialGradient>
        </defs>

        <g className={action === 'drag' ? '' : 'pix-pet-float'}>
          {/* 1. Curving plump whale tail sweeping gracefully to the right */}
          <g className={fastTail ? 'pix-pet-tail fast' : 'pix-pet-tail'}>
            <path
              d="M118,162 C140,168 159,158 167,135 C170,124 181,119 190,124 C185,134 180,141 176,147 C182,154 179,166 168,174 C151,185 128,186 112,176 Z"
              fill="url(#pixWhaleTail)" stroke={ink} strokeWidth="2.1" strokeLinejoin="round"
            />
            <path
              d="M116,174 C135,180 155,177 166,168 C161,175 147,183 128,183 C121,182 115,179 113,175 Z"
              fill="#A5BBE4" stroke={ink} strokeWidth="1.2" strokeLinejoin="round"
            />
          </g>

          {/* 2. Voluminous wavy royal-blue anime back hair */}
          <path
            d="M49,64 C32,80 28,108 32,126 C21,134 19,151 28,159 C25,167 34,173 45,168 C50,174 58,173 65,166 L127,166 C134,173 142,174 147,168 C158,173 167,167 164,159 C173,151 171,134 160,126 C164,108 160,80 143,64 C132,42 114,32 96,32 C78,32 60,42 49,64 Z"
            fill="url(#pixWhaleHairBack)" stroke={ink} strokeWidth="2.1" strokeLinejoin="round"
          />
          {/* Soft layered anime hair curls & highlights */}
          <path d="M40,124 C29,134 29,149 38,156 C36,147 38,137 45,130 Z" fill="#6396F2" opacity="0.58" />
          <path d="M152,124 C163,134 163,149 154,156 C156,147 154,137 147,130 Z" fill="#6396F2" opacity="0.58" />
          <path d="M48,142 C41,150 41,160 48,165" fill="none" stroke="#80B3FF" strokeWidth="2" strokeLinecap="round" opacity="0.6" />
          <path d="M144,142 C151,150 151,160 144,165" fill="none" stroke="#80B3FF" strokeWidth="2" strokeLinecap="round" opacity="0.6" />

          {/* 3. White frilly lace maid headdress (fine multi-scallop anime ruffles) */}
          <g>
            <path
              d="M41,74 C37,67 38,60 44,57 C42,49 46,43 53,41 C54,33 60,28 67,28 C70,21 77,17 85,19 C89,14 103,14 107,19 C115,17 122,21 125,28 C132,28 138,33 139,41 C146,43 150,49 148,57 C154,60 155,67 151,74 C143,55 124,39 96,39 C68,39 49,55 41,74 Z"
              fill="#FFFFFF" stroke={ink} strokeWidth="1.9" strokeLinejoin="round"
            />
            <path
              d="M47,68 C55,48 73,34 96,34 C119,34 137,48 145,68"
              fill="none" stroke="#CBD9F4" strokeWidth="1.7"
            />
            {/* Delicate lace pleat lines */}
            <path
              d="M54,48 L59,53 M66,38 L70,44 M80,31 L82,38 M96,28 L96,36 M112,31 L110,38 M126,38 L122,44 M138,48 L133,53"
              stroke="#D2DFF7" strokeWidth="1.3" strokeLinecap="round"
            />
          </g>

          {/* 4. Plush horizontal whale-fin ears */}
          <g className="pix-pet-ear-l">
            <path
              d="M48,80 C34,80 20,86 12,94 C21,101 35,101 47,96 Z"
              fill="#27438B" stroke={ink} strokeWidth="2" strokeLinejoin="round"
            />
            <path d="M17,95 C25,99 36,99 46,95 C38,92 26,91 17,95 Z" fill="#E6EFFD" />
          </g>
          <g className="pix-pet-ear-r">
            <path
              d="M144,80 C158,80 172,86 180,94 C171,101 157,101 145,96 Z"
              fill="#27438B" stroke={ink} strokeWidth="2" strokeLinejoin="round"
            />
            <path d="M175,95 C167,99 156,99 146,95 C154,92 166,91 175,95 Z" fill="#E6EFFD" />
          </g>

          {/* 5. Chibi Maid Dress, Ruffled Apron & Tiny Whale Emblem */}
          <g>
            {/* White scalloped petticoat hem */}
            <path
              d="M52,175 C54,184 62,186 68,181 C73,188 83,189 89,184 C94,189 102,189 107,184 C113,189 123,188 128,181 C134,186 142,184 144,175 Z"
              fill="#FFFFFF" stroke={ink} strokeWidth="1.9" strokeLinejoin="round"
            />
            {/* Flared navy maid skirt */}
            <path
              d="M68,144 L124,144 L142,174 C130,182 114,185 96,185 C78,185 62,182 50,174 Z"
              fill="url(#pixWhaleDress)" stroke={ink} strokeWidth="2" strokeLinejoin="round"
            />
            {/* Delicate skirt hem trim + two warm gold mini bows */}
            <path d="M55,171 C70,179 122,179 137,171" fill="none" stroke="#627BC0" strokeWidth="1.2" strokeDasharray="2 3" />
            <g transform="translate(65,172)">
              <path d="M0,0 L-6,-4 L-5,4 Z M0,0 L6,-4 L5,4 Z" fill="#D9B791" stroke={ink} strokeWidth="1.2" strokeLinejoin="round" />
              <circle cx="0" cy="0" r="1.4" fill="#F2D7B6" stroke={ink} strokeWidth="1" />
            </g>
            <g transform="translate(127,172)">
              <path d="M0,0 L-6,-4 L-5,4 Z M0,0 L6,-4 L5,4 Z" fill="#D9B791" stroke={ink} strokeWidth="1.2" strokeLinejoin="round" />
              <circle cx="0" cy="0" r="1.4" fill="#F2D7B6" stroke={ink} strokeWidth="1" />
            </g>

            {/* Puffed navy sleeves with crisp white lace cuffs */}
            <path d="M65,127 C53,130 49,141 54,149 L68,150 L71,127 Z" fill="url(#pixWhaleDress)" stroke={ink} strokeWidth="1.9" strokeLinejoin="round" />
            <path d="M52,143 C56,141 61,142 64,145" fill="none" stroke="#FFFFFF" strokeWidth="2.4" strokeLinecap="round" />
            <path d="M127,127 C139,130 143,141 138,149 L124,150 L121,127 Z" fill="url(#pixWhaleDress)" stroke={ink} strokeWidth="1.9" strokeLinejoin="round" />
            <path d="M140,143 C136,141 131,142 128,145" fill="none" stroke="#FFFFFF" strokeWidth="2.4" strokeLinecap="round" />

            {/* Navy bodice */}
            <rect x="70" y="124" width="52" height="24" rx="5" fill="url(#pixWhaleDress)" stroke={ink} strokeWidth="1.9" />

            {/* White ruffled maid apron bib + scalloped apron skirt */}
            <path
              d="M75,125 C71,132 73,141 78,145 L114,145 C119,141 121,132 117,125 Z"
              fill="#FFFFFF" stroke={ink} strokeWidth="1.8" strokeLinejoin="round"
            />
            <path
              d="M77,147 L115,147 C121,153 123,163 118,171 C111,178 104,180 96,180 C88,180 81,178 74,171 C69,163 71,153 77,147 Z"
              fill="#FFFFFF" stroke={ink} strokeWidth="1.8" strokeLinejoin="round"
            />
            {/* Apron inner lace trim */}
            <path
              d="M78,151 C74,157 74,165 78,170 C84,175 90,176 96,176 C102,176 108,175 114,170 C118,165 118,157 114,151"
              fill="none" stroke="#D5E2F8" strokeWidth="1.4" strokeDasharray="2.5 2.5"
            />
            {/* Navy waist belt */}
            <rect x="72" y="143" width="48" height="6" rx="2.5" fill="#233468" stroke={ink} strokeWidth="1.7" />

            {/* Signature tiny dark-blue whale embroidered on apron */}
            <g transform="translate(96, 161) scale(0.76)">
              <path d="M2,8 C2,3 8,1 13,2 C17,3 19,6 19,9 C21,8 23,6 24,5 C24,8 22,10 20,11 C19,14 14,15 9,15 C4,15 2,12 2,8 Z" fill="#2A4A96" />
              <path d="M4,11 C7,13 13,13 16,11 C14,14 8,14 4,11 Z" fill="#FFFFFF" />
              <circle cx="7" cy="7.5" r="1.15" fill="#FFFFFF" />
            </g>

            {/* Collar navy bow + cyan diamond gem brooch */}
            <g transform="translate(96, 129)">
              <path d="M0,0 L-11,-5.5 L-12,5 L-2,2 Z" fill="#2D4282" stroke={ink} strokeWidth="1.6" strokeLinejoin="round" />
              <path d="M0,0 L11,-5.5 L12,5 L2,2 Z" fill="#2D4282" stroke={ink} strokeWidth="1.6" strokeLinejoin="round" />
              <path d="M-2,2 L-6,11 L-1,9 Z M2,2 L6,11 L1,9 Z" fill="#243568" stroke={ink} strokeWidth="1.4" strokeLinejoin="round" />
              <polygon points="0,-3.4 3,0.4 0,4.2 -3,0.4" fill="#9EE7FF" stroke={ink} strokeWidth="1.3" />
            </g>

            {/* Cute chibi hands (reference pose: left hand pointing inward, right hand open!) */}
            <path
              d="M58,143 C54,137 56,129 62,128 C66,127 70,130 69,134 C72,135 71,141 65,144 Z"
              fill="url(#pixWhaleSkin)" stroke={ink} strokeWidth="1.7" strokeLinejoin="round"
            />
            <path
              d="M134,143 C140,139 147,133 143,128 C140,126 135,129 132,133 C129,135 128,141 134,143 Z"
              fill="url(#pixWhaleSkin)" stroke={ink} strokeWidth="1.7" strokeLinejoin="round"
            />
          </g>

          {/* 6. Soft Rounded Chibi Anime Head & Face */}
          <path
            d="M50,82 C49,56 68,42 96,42 C124,42 143,56 142,82 C142,108 124,125 96,125 C68,125 50,108 50,82 Z"
            fill="url(#pixWhaleSkin)" stroke={ink} strokeWidth="2.1"
          />
          {/* Soft rosy anime cheek blush + tiny pink blush lines */}
          <ellipse cx="64" cy="105" rx="11.5" ry="6.5" fill="url(#pixWhaleBlush)" opacity={happy || eating || stressed ? '1' : '0.82'} />
          <ellipse cx="128" cy="105" rx="11.5" ry="6.5" fill="url(#pixWhaleBlush)" opacity={happy || eating || stressed ? '1' : '0.82'} />
          <g stroke="#FF85A5" strokeWidth="1.1" strokeLinecap="round" opacity="0.55">
            <line x1="60" y1="106" x2="62" y2="103" /><line x1="64" y1="106" x2="66" y2="103" />
            <line x1="126" y1="106" x2="128" y2="103" /><line x1="130" y1="106" x2="132" y2="103" />
          </g>

          {/* 7. Sparkling Large Chibi Anime Sapphire Eyes */}
          {sleeping ? (
            <g fill="none" stroke={ink} strokeWidth="2.4" strokeLinecap="round">
              <path d="M62,94 Q73,102 84,94" />
              <path d="M108,94 Q119,102 130,94" />
            </g>
          ) : happy ? (
            <g fill="none" stroke={ink} strokeWidth="2.7" strokeLinecap="round">
              <path d="M62,97 Q73,84 84,97" />
              <path d="M108,97 Q119,84 130,97" />
              <circle cx="57" cy="86" r="2.2" fill="#60A5FA" stroke="none" />
              <circle cx="135" cy="86" r="2.2" fill="#60A5FA" stroke="none" />
            </g>
          ) : eating ? (
            <g fill="none" stroke={ink} strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
              <path d="M64,89 L79,95 L64,100" />
              <path d="M128,89 L113,95 L128,100" />
            </g>
          ) : (
            <g className={stressed ? '' : 'pix-pet-eyes'}>
              {/* Left sapphire eye */}
              <g>
                <ellipse cx="73.5" cy="95.5" rx="12" ry="13.2" fill="#FFFFFF" stroke={ink} strokeWidth="1.5" />
                <ellipse cx="74.5" cy="96.5" rx="9.2" ry="10.8" fill="url(#pixWhaleEye)" />
                <ellipse cx="74.5" cy="94.8" rx="4.4" ry="5.3" fill="#131F50" />
                <ellipse cx="74.5" cy="103" rx="6" ry="3" fill="#B5ECFF" opacity="0.92" />
                <circle cx="69.8" cy="90.2" r="3.6" fill="#FFFFFF" />
                <circle cx="78.8" cy="100.2" r="1.6" fill="#FFFFFF" />
                {stressed && <path d="M63,103 Q74,111 84,103" fill="#C4EEFF" opacity="0.86" />}
                <path d="M60,92 C63,80 79,79 86,88" fill="none" stroke={ink} strokeWidth="3.2" strokeLinecap="round" />
                <path d="M63,81 Q73,77 82,81" fill="none" stroke={ink} strokeWidth="1.1" strokeLinecap="round" opacity="0.55" />
              </g>
              {/* Right sapphire eye */}
              <g>
                <ellipse cx="118.5" cy="95.5" rx="12" ry="13.2" fill="#FFFFFF" stroke={ink} strokeWidth="1.5" />
                <ellipse cx="117.5" cy="96.5" rx="9.2" ry="10.8" fill="url(#pixWhaleEye)" />
                <ellipse cx="117.5" cy="94.8" rx="4.4" ry="5.3" fill="#131F50" />
                <ellipse cx="117.5" cy="103" rx="6" ry="3" fill="#B5ECFF" opacity="0.92" />
                <circle cx="112.8" cy="90.2" r="3.6" fill="#FFFFFF" />
                <circle cx="121.8" cy="100.2" r="1.6" fill="#FFFFFF" />
                {stressed && <path d="M108,103 Q118,111 129,103" fill="#C4EEFF" opacity="0.86" />}
                <path d="M132,92 C129,80 113,79 106,88" fill="none" stroke={ink} strokeWidth="3.2" strokeLinecap="round" />
                <path d="M129,81 Q119,77 110,81" fill="none" stroke={ink} strokeWidth="1.1" strokeLinecap="round" opacity="0.55" />
              </g>
            </g>
          )}

          {/* Expressive Anime Eyebrows */}
          {stressed ? (
            <g fill="none" stroke="#253E82" strokeWidth="2" strokeLinecap="round">
              <path d="M64,79 Q73,77 81,73" />
              <path d="M128,79 Q119,77 111,73" />
            </g>
          ) : !sleeping && (
            <g fill="none" stroke="#253E82" strokeWidth="1.7" strokeLinecap="round" opacity="0.78">
              <path d="M65,77 Q73,74 80,77" />
              <path d="M112,77 Q119,74 127,77" />
            </g>
          )}

          {/* Mouth */}
          {stressed ? (
            <path d="M89,110 C89,106 103,106 103,110 C103,118 100,120 96,120 C92,120 89,118 89,110 Z" fill="#EB8B7E" stroke={ink} strokeWidth="1.8" />
          ) : eating ? (
            <g>
              <ellipse cx="96" cy="113" rx="6.5" ry="5.5" fill="#EB8B7E" stroke={ink} strokeWidth="1.7" />
              <path d="M102,115 C109,110 118,113 118,119 C118,124 109,126 103,121 Z" fill="#F5B041" stroke={ink} strokeWidth="1.5" />
            </g>
          ) : happy ? (
            <path d="M88,109 Q96,121 104,109 Z" fill="#F28482" stroke={ink} strokeWidth="1.7" strokeLinejoin="round" />
          ) : sleeping ? (
            <circle cx="96" cy="113" r="2.2" fill="#EB8B7E" />
          ) : (
            <path d="M90,111 Q93,115 96,112 Q99,115 102,111" fill="none" stroke={ink} strokeWidth="1.9" strokeLinecap="round" />
          )}

          {/* Coding glasses when AI is busy */}
          {busy && (
            <g fill="none" stroke="#FACC15" strokeWidth="2">
              <circle cx="73.5" cy="95.5" r="14" />
              <circle cx="118.5" cy="95.5" r="14" />
              <line x1="87.5" y1="95" x2="104.5" y2="95" />
            </g>
          )}

          {/* 8. Layered Silky Royal-Blue Anime Bangs & Ribbed Hair Shine */}
          <g>
            <path
              d="M47,87 C45,54 66,37 96,37 C126,37 147,54 145,87 C140,79 135,72 129,67 C128,78 123,85 117,88 C116,76 111,67 105,62 C103,75 98,84 94,88 C92,77 89,67 84,62 C80,74 75,83 68,87 C65,77 63,70 59,66 C55,73 51,80 47,87 Z"
              fill="url(#pixWhaleHair)" stroke={ink} strokeWidth="2" strokeLinejoin="round"
            />
            {/* Cheek-framing tapering side locks */}
            <path
              d="M48,80 C43,99 45,116 54,126 C50,113 51,98 56,87 Z"
              fill="url(#pixWhaleHair)" stroke={ink} strokeWidth="1.8" strokeLinejoin="round"
            />
            <path
              d="M144,80 C149,99 147,116 138,126 C142,113 141,98 136,87 Z"
              fill="url(#pixWhaleHair)" stroke={ink} strokeWidth="1.8" strokeLinejoin="round"
            />
            {/* Anime ribbon hair highlight across bangs */}
            <path
              d="M60,60 Q68,54 75,58 L72,62 Q67,59 61,63 Z M80,55 Q90,51 100,55 L97,60 Q90,56 83,60 Z M106,56 Q116,53 128,60 L125,64 Q115,58 107,61 Z"
              fill="#9CD0FF" opacity="0.72"
            />
          </g>

          {/* 9. Sky-blue twin-loop ribbon bow prominently pinned on right ear (on top of hair!) */}
          <g className="pix-pet-ear-r">
            <g transform="translate(147, 79) rotate(-10)">
              <path d="M0,1 C-10,-9 -16,2 -11,9 C-6,12 -2,6 0,2 Z" fill="url(#pixWhaleBow)" stroke={ink} strokeWidth="1.8" strokeLinejoin="round" />
              <path d="M0,1 C10,-9 16,2 11,9 C6,12 2,6 0,2 Z" fill="url(#pixWhaleBow)" stroke={ink} strokeWidth="1.8" strokeLinejoin="round" />
              <path d="M-2,4 L-6,12 M2,4 L6,12" stroke="#3E92F0" strokeWidth="2.4" strokeLinecap="round" />
              <circle cx="0" cy="2" r="3.2" fill="#A2DCFF" stroke={ink} strokeWidth="1.6" />
            </g>
          </g>

          {/* Sweat drops + floating '?' marks in meme/stressed mode ("压力一只蓝色大肥鱼？") */}
          {stressed && (
            <g>
              <path d="M129,70 C129,70 133,76 133,79.5 C133,82 131.2,83.5 129,83.5 C126.8,83.5 125,82 125,79.5 C125,76 129,70 129,70 Z" fill="#C4EEFF" stroke={ink} strokeWidth="1.4" />
              <path d="M54,82 C54,82 57,86.5 57,89 C57,91 55.6,92 54,92 C52.4,92 51,91 51,89 C51,86.5 54,82 54,82 Z" fill="#C4EEFF" stroke={ink} strokeWidth="1.3" />
              <g className="pix-pet-q" fontWeight="900" fontSize="24" fontFamily="system-ui, sans-serif">
                <text x="8" y="68" fill="#2A54B8" stroke="#FFFFFF" strokeWidth="4" paintOrder="stroke">?</text>
                <text x="166" y="64" fill="#2A54B8" stroke="#FFFFFF" strokeWidth="4" paintOrder="stroke">?</text>
              </g>
            </g>
          )}

          {/* Rubik's cube prop held in front when playing */}
          {cube && (
            <g className="pix-pet-cube">
              <rect x="86" y="146" width="20" height="20" rx="3.5" fill="#1E293B" stroke="#F8FAFC" strokeWidth="1.4" />
              <rect x="88.5" y="148.5" width="6" height="6" fill="#EF4444" />
              <rect x="97.5" y="148.5" width="6" height="6" fill="#FACC15" />
              <rect x="88.5" y="157.5" width="6" height="6" fill="#22C55E" />
              <rect x="97.5" y="157.5" width="6" height="6" fill="#38BDF8" />
            </g>
          )}

          {/* Sleeping Zzz */}
          {sleeping && (
            <g className="pix-pet-zzz" fill="#7FB8FF" stroke={ink} strokeWidth="0.8" fontWeight="800" fontSize="16">
              <text x="150" y="44">Z</text>
              <text x="164" y="31" fontSize="12">z</text>
            </g>
          )}
        </g>
      </svg>
    )
  }
  function FloatingPetOverlay({ session, remote }: any) {
    const store = usePetStore()
    const isBusy = Boolean(session?.streaming)
    const prevBusyRef = useRef(isBusy)
    const actorRef = useRef<HTMLDivElement | null>(null)
    const posRef = useRef({
      x: Math.round((window.innerWidth || 1200) * store.state.rx),
      y: Math.round((window.innerHeight || 760) * store.state.ry),
    })
    const [renderPos, setRenderPos] = useState(posRef.current)
    const [facingRight, setFacingRight] = useState(false)
    const [dragging, setDragging] = useState(false)
    const [squash, setSquash] = useState({ sx: 1, sy: 1, rot: 0 })
    const [bursts, setBursts] = useState<{ id: number; glyph: string }[]>([])
    const [menuPos, setMenuPos] = useState<{ x: number; y: number } | null>(null)
    const [quickChatOpen, setQuickChatOpen] = useState(false)
    const [quickChatText, setQuickChatText] = useState('')

    const rafRef = useRef<number>(0)
    const modeRef = useRef<'none' | 'walk' | 'flight'>('none')
    const pokeRef = useRef<{ count: number; lastAt: number }>({ count: 0, lastAt: 0 })
    const dragRef = useRef<{
      active: boolean
      moved: boolean
      startX: number
      startY: number
      offsetX: number
      offsetY: number
      samples: { x: number; y: number; t: number }[]
    }>({ active: false, moved: false, startX: 0, startY: 0, offsetX: 0, offsetY: 0, samples: [] })

    const petW = Math.round(118 * store.state.scale)
    const petH = Math.round(petW * 1.04)

    const addBurst = (glyph: string) => {
      const id = Date.now() + Math.random()
      setBursts((prev: any[]) => [...prev.slice(-4), { id, glyph }])
      setTimeout(() => setBursts((prev: any[]) => prev.filter(b => b.id !== id)), 900)
    }

    const triggerSquash = (sx: number, sy: number, rot = 0) => {
      setSquash({ sx, sy, rot })
      setTimeout(() => setSquash({ sx: 1, sy: 1, rot: 0 }), 170)
    }

    const clampToViewport = (x: number, y: number) => {
      const vw = window.innerWidth || 1200
      const vh = window.innerHeight || 760
      return {
        x: clamp(x, 12, Math.max(12, vw - petW - 12)),
        y: clamp(y, 44, Math.max(44, vh - petH - 28)),
      }
    }

    const stopMotion = () => {
      if (rafRef.current) { cancelAnimationFrame(rafRef.current); rafRef.current = 0 }
      modeRef.current = 'none'
    }

    const startWalk = () => {
      if (dragRef.current.active || modeRef.current === 'flight' || runtimeAction === 'sleep') return
      stopMotion()
      const vw = window.innerWidth || 1200
      const vh = window.innerHeight || 760
      const cur = posRef.current
      const tx = clamp(cur.x + (Math.random() < 0.5 ? -1 : 1) * (120 + Math.random() * 240), 24, Math.max(24, vw - petW - 24))
      const ty = clamp(cur.y + (Math.random() - 0.5) * 140, 60, Math.max(60, vh - petH - 36))
      setFacingRight(tx > cur.x)
      modeRef.current = 'walk'
      setTimedAction('walk', 0)
      const sx = cur.x
      const sy = cur.y
      const dist = Math.hypot(tx - sx, ty - sy)
      const dur = clamp(dist * 7.5, 1600, 4600)
      const t0 = performance.now()
      const step = (now: number) => {
        if (modeRef.current !== 'walk') return
        const p = Math.min(1, (now - t0) / dur)
        const ease = p < 0.5 ? 2 * p * p : 1 - Math.pow(-2 * p + 2, 2) / 2
        const wave = Math.sin(p * Math.PI * 5) * 7
        const next = clampToViewport(sx + (tx - sx) * ease, sy + (ty - sy) * ease + wave)
        posRef.current = next
        setRenderPos(next)
        if (p < 1) {
          rafRef.current = requestAnimationFrame(step)
        } else {
          modeRef.current = 'none'
          if (runtimeAction === 'walk') setTimedAction('idle', 0)
          updateState({ rx: next.x / Math.max(1, vw), ry: next.y / Math.max(1, vh) })
        }
      }
      rafRef.current = requestAnimationFrame(step)
    }

    const startFlight = (vx0: number, vy0: number) => {
      stopMotion()
      modeRef.current = 'flight'
      updateState({ throws: state.throws + 1 })
      setTimedAction('dizzy', 0)
      say(pick(THROW_LINES), 5500)
      addBurst('💫')
      let vx = clamp(vx0, -1800, 1800)
      let vy = clamp(vy0, -1600, 1600)
      let x = posRef.current.x
      let y = posRef.current.y
      let last = performance.now()
      const gravity = 1550
      const bounce = 0.62
      const airDrag = 0.992

      const step = (now: number) => {
        if (modeRef.current !== 'flight') return
        const dt = Math.min(0.04, Math.max(0.004, (now - last) / 1000))
        last = now
        const vw = window.innerWidth || 1200
        const vh = window.innerHeight || 760
        const minX = 12
        const maxX = Math.max(12, vw - petW - 12)
        const minY = 44
        const maxY = Math.max(44, vh - petH - 28)

        // Sub-stepped integration (mirrors dsh-pet flight-integrate.ts)
        const substeps = Math.max(1, Math.min(6, Math.ceil((Math.hypot(vx, vy) * dt) / 28)))
        const sdt = dt / substeps
        let bounced = false
        for (let i = 0; i < substeps; i++) {
          vy += gravity * sdt
          vx *= Math.pow(airDrag, sdt * 60)
          x += vx * sdt
          y += vy * sdt
          if (x < minX) { x = minX; vx = Math.abs(vx) * bounce; bounced = true; setFacingRight(true) }
          else if (x > maxX) { x = maxX; vx = -Math.abs(vx) * bounce; bounced = true; setFacingRight(false) }
          if (y < minY) { y = minY; vy = Math.abs(vy) * bounce; bounced = true }
          else if (y > maxY) {
            y = maxY
            if (Math.abs(vy) > 120) { vy = -Math.abs(vy) * bounce; bounced = true }
            else { vy = 0 }
            vx *= 0.84
          }
        }
        if (bounced) triggerSquash(1.22, 0.78, clamp(vx * 0.015, -14, 14))
        posRef.current = { x, y }
        setRenderPos({ x, y })
        if (y >= maxY - 1 && Math.abs(vx) < 28 && Math.abs(vy) < 28) {
          modeRef.current = 'none'
          triggerSquash(1.16, 0.84, 0)
          updateState({ rx: x / Math.max(1, vw), ry: y / Math.max(1, vh) })
          setTimedAction('dizzy', 1600)
          return
        }
        rafRef.current = requestAnimationFrame(step)
      }
      rafRef.current = requestAnimationFrame(step)
    }

    // Command channel from control panel & store
    useEffect(() => {
      const onCmd = (cmd: string, arg?: any) => {
        if (cmd === 'burst' && typeof arg === 'string') addBurst(arg)
        else if (cmd === 'walk') startWalk()
        else if (cmd === 'stopMotion') stopMotion()
        else if (cmd === 'snap') {
          const vw = window.innerWidth || 1200
          const vh = window.innerHeight || 760
          const next = clampToViewport(vw * state.rx, vh * state.ry)
          posRef.current = next
          setRenderPos(next)
        }
      }
      cmdListeners.add(onCmd)
      return () => { cmdListeners.delete(onCmd) }
    }, [petW, petH])

    // Keep pet inside viewport on resize
    useEffect(() => {
      const onResize = () => {
        const vw = window.innerWidth || 1200
        const vh = window.innerHeight || 760
        const next = clampToViewport(vw * state.rx, vh * state.ry)
        posRef.current = next
        setRenderPos(next)
      }
      window.addEventListener('resize', onResize)
      return () => { window.removeEventListener('resize', onResize); stopMotion() }
    }, [petW, petH])

    // React to AI streaming start/end
    useEffect(() => {
      if (isBusy && !prevBusyRef.current) {
        if (runtimeAction !== 'sleep') {
          say('老板开干了！蓝胖鱼戴好眼镜帮你盯紧进度~', 5500)
          addBurst('⚡')
        }
      } else if (!isBusy && prevBusyRef.current) {
        if (runtimeAction !== 'sleep') {
          setTimedAction('happy', 2600)
          say('搞定啦！快验收成果，顺便赏条小鱼干吧~', 6500)
          addBurst('🎉')
        }
      }
      prevBusyRef.current = isBusy
    }, [isBusy])

    // Autonomous walk, whispers, and gentle hunger decay
    useEffect(() => {
      const timer = setInterval(() => {
        if (Date.now() >= bubbleUntil && runtimeBubble) emit()
        if (runtimeAction === 'sleep' || dragRef.current.active || modeRef.current !== 'none') return
        if (isBusy) return
        const roll = Math.random()
        if (state.autoWalk && roll < 0.34) {
          startWalk()
        } else if (roll < 0.56) {
          playCube()
        } else if (roll < 0.8) {
          say(pick(IDLE_WHISPERS), 6500)
        }
      }, 13000)
      const hungerTimer = setInterval(() => {
        if (state.hunger > 15) updateState({ hunger: Math.max(15, state.hunger - 1) })
      }, 90000)
      return () => { clearInterval(timer); clearInterval(hungerTimer) }
    }, [isBusy, petW, petH])

    // Close context menu on outside click
    useEffect(() => {
      if (!menuPos) return
      const close = () => setMenuPos(null)
      window.addEventListener('pointerdown', close)
      return () => window.removeEventListener('pointerdown', close)
    }, [menuPos])

    const onPointerDown = (e: any) => {
      if (e.button !== 0) return
      e.preventDefault()
      setMenuPos(null)
      stopMotion()
      const cur = posRef.current
      dragRef.current = {
        active: true,
        moved: false,
        startX: e.clientX,
        startY: e.clientY,
        offsetX: e.clientX - cur.x,
        offsetY: e.clientY - cur.y,
        samples: [{ x: e.clientX, y: e.clientY, t: performance.now() }],
      }
      setDragging(true)

      const onMove = (ev: PointerEvent) => {
        const d = dragRef.current
        if (!d.active) return
        const dx = ev.clientX - d.startX
        const dy = ev.clientY - d.startY
        if (!d.moved && Math.hypot(dx, dy) > 6) {
          d.moved = true
          if (runtimeAction !== 'sleep') setTimedAction('drag', 0)
        }
        if (!d.moved) return
        const next = clampToViewport(ev.clientX - d.offsetX, ev.clientY - d.offsetY)
        const prev = posRef.current
        if (Math.abs(next.x - prev.x) > 1) setFacingRight(next.x > prev.x)
        posRef.current = next
        setRenderPos(next)
        const now = performance.now()
        d.samples.push({ x: ev.clientX, y: ev.clientY, t: now })
        if (d.samples.length > 6) d.samples.shift()
        const tilt = clamp((next.x - prev.x) * 1.4, -18, 18)
        setSquash({ sx: 0.96, sy: 1.06, rot: tilt })
      }

      const onUp = () => {
        window.removeEventListener('pointermove', onMove)
        window.removeEventListener('pointerup', onUp)
        const d = dragRef.current
        d.active = false
        setDragging(false)
        setSquash({ sx: 1, sy: 1, rot: 0 })

        if (!d.moved) {
          // Short tap -> poke / pet interaction
          if (runtimeAction === 'sleep') {
            say(pick(SLEEP_REFUSE), 4500)
            triggerSquash(1.08, 0.92, 0)
            return
          }
          const now = Date.now()
          const streak = now - pokeRef.current.lastAt < 1800 ? pokeRef.current.count + 1 : 1
          pokeRef.current = { count: streak, lastAt: now }
          updateState({ mood: clamp(state.mood + 6, 0, 100), pokes: state.pokes + 1 })
          triggerSquash(1.22, 0.8, 0)
          if (streak >= 3) {
            setTimedAction('dizzy', 1800)
            say(pick(MULTI_POKE_LINES), 5000)
            addBurst('💢')
          } else {
            setTimedAction('happy', 1800)
            say(pick(POKE_LINES), 4800)
            addBurst('💙')
          }
          return
        }

        // Compute release velocity for throw physics
        const first = d.samples[0]
        const last = d.samples[d.samples.length - 1]
        const dt = Math.max(0.016, ((last?.t || 0) - (first?.t || 0)) / 1000)
        const vx = ((last?.x || 0) - (first?.x || 0)) / dt
        const vy = ((last?.y || 0) - (first?.y || 0)) / dt
        if (state.physics && Math.hypot(vx, vy) > 320 && runtimeAction !== 'sleep') {
          startFlight(vx, vy)
        } else {
          if (runtimeAction === 'drag') setTimedAction('idle', 0)
          const vw = window.innerWidth || 1200
          const vh = window.innerHeight || 760
          updateState({ rx: posRef.current.x / Math.max(1, vw), ry: posRef.current.y / Math.max(1, vh) })
          triggerSquash(1.12, 0.88, 0)
        }
      }

      window.addEventListener('pointermove', onMove)
      window.addEventListener('pointerup', onUp)
    }

    const onContextMenu = (e: any) => {
      e.preventDefault()
      const vw = window.innerWidth || 1200
      const vh = window.innerHeight || 760
      setMenuPos({
        x: clamp(e.clientX, 10, Math.max(10, vw - 180)),
        y: clamp(e.clientY, 40, Math.max(40, vh - 260)),
      })
    }

    if (!store.state.visible) return null
    const effectiveAction: PetAction = dragging
      ? 'drag'
      : store.action === 'sleep'
        ? 'sleep'
        : isBusy && store.action === 'idle'
          ? 'busy'
          : store.action

    return (
      <div className="pix-pet-layer" aria-label="蓝色大肥鱼桌面悬浮层">
        <div
          ref={actorRef}
          className={`pix-pet-actor ${dragging ? 'dragging' : ''}`}
          style={{ transform: `translate3d(${Math.round(renderPos.x)}px, ${Math.round(renderPos.y)}px, 0)` }}
          onPointerDown={onPointerDown}
          onContextMenu={onContextMenu}
          title="拖动/甩飞 · 单击摸头 · 右键打开互动菜单"
        >
          {store.bubbleVisible && store.bubble && (
            <div className="pix-pet-speech" onPointerDown={(e: any) => e.stopPropagation()}>
              {store.bubble}
            </div>
          )}
          {bursts.map((b: any) => (
            <span key={b.id} className="pix-pet-burst">{b.glyph}</span>
          ))}
          <div
            className="pix-pet-body"
            style={{ transform: `scale(${squash.sx}, ${squash.sy}) rotate(${squash.rot}deg)` }}
          >
            <BlueFishSvg action={effectiveAction} facingRight={facingRight} size={petW} />
          </div>
          {quickChatOpen && (
            <div className="pix-pet-quickchat" onPointerDown={(e: any) => e.stopPropagation()}>
              <input
                className="dsw-input"
                style={{ fontSize: 12, padding: '3px 7px' }}
                autoFocus
                value={quickChatText}
                placeholder="陪蓝胖鱼唠两句…"
                onChange={(e: any) => setQuickChatText(e.target.value)}
                onKeyDown={(e: any) => {
                  if (e.key === 'Escape') setQuickChatOpen(false)
                  if (e.key === 'Enter' && quickChatText.trim()) {
                    handleTalk(quickChatText, remote)
                    setQuickChatText('')
                    setQuickChatOpen(false)
                  }
                }}
              />
              <button
                type="button"
                className="dsw-btn-primary"
                style={{ padding: '3px 8px', fontSize: 11.5 }}
                onClick={() => {
                  if (!quickChatText.trim()) return
                  handleTalk(quickChatText, remote)
                  setQuickChatText('')
                  setQuickChatOpen(false)
                }}
              >
                发送
              </button>
            </div>
          )}
        </div>

        {menuPos && (
          <div
            className="pix-pet-menu"
            style={{ left: menuPos.x, top: menuPos.y }}
            onPointerDown={(e: any) => e.stopPropagation()}
          >
            <button type="button" onClick={() => { setMenuPos(null); feedSnack('fish') }}>🍪 喂小鱼干</button>
            <button type="button" onClick={() => { setMenuPos(null); feedSnack('coffee') }}>☕ 喂冰美式</button>
            <button type="button" onClick={() => { setMenuPos(null); feedSnack('taiyaki') }}>🍡 喂鲷鱼烧</button>
            <hr />
            <button type="button" onClick={() => { setMenuPos(null); playCube() }}>🎲 玩魔方</button>
            <button type="button" onClick={() => { setMenuPos(null); triggerWalk() }}>🚶 溜达两圈</button>
            <button type="button" onClick={() => { setMenuPos(null); toggleSleep() }}>
              {store.action === 'sleep' ? '☀️ 叫醒蓝胖鱼' : '💤 打个盹'}
            </button>
            <button type="button" onClick={() => { setMenuPos(null); setQuickChatOpen(v => !v) }}>💬 陪唠两句</button>
            <hr />
            <button type="button" onClick={() => { setMenuPos(null); resetCorner() }}>📍 归位到右下角</button>
            <button type="button" onClick={() => { setMenuPos(null); updateState({ visible: false }); ui?.toast?.('已暂时收起蓝胖鱼，可在右侧「桌宠」面板随时唤回') }}>
              👁 暂时收起悬浮鱼
            </button>
          </div>
        )}
      </div>
    )
  }

  function PetControlPanel({ session, remote }: any) {
    const store = usePetStore()
    const [chatInput, setChatInput] = useState('')
    const isBusy = Boolean(session?.streaming)
    const effectiveAction: PetAction = store.action === 'sleep' ? 'sleep' : (isBusy && store.action === 'idle' ? 'busy' : store.action)

    const statusLabel = useMemo(() => {
      if (effectiveAction === 'busy') return '跟着忙前忙后'
      if (effectiveAction === 'eat') return '正在炫零食'
      if (effectiveAction === 'cube') return '专心玩魔方'
      if (effectiveAction === 'walk') return '桌面溜达中'
      if (effectiveAction === 'sleep') return '打盹补觉中'
      if (effectiveAction === 'dizzy') return '被甩晕乎乎'
      if (effectiveAction === 'happy') return '开心冒泡泡'
      return '自由摸鱼中'
    }, [effectiveAction])

    const sendChat = () => {
      if (!chatInput.trim()) return
      handleTalk(chatInput, remote)
      setChatInput('')
    }

    return (
      <div className="dsw-plugin-stack">
        <div className="dsw-surface-card dsw-plugin-stack">
          <div className="dsw-row-between">
            <span className="dsw-card-title">蓝色大肥鱼桌宠</span>
            <span className="dsw-tag">{statusLabel}</span>
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 8, padding: '6px 0' }}>
            <BlueFishSvg action={effectiveAction} facingRight={false} size={118} />
            <div className="dsw-muted" style={{ fontSize: 12, textAlign: 'center' }}>{store.bubble}</div>
          </div>
          <div className="dsw-metric-grid">
            <div>
              <div className="dsw-muted">饱食度</div>
              <div className="dsw-metric-val">{store.state.hunger}%</div>
            </div>
            <div>
              <div className="dsw-muted">心情值</div>
              <div className="dsw-metric-val">{store.state.mood}%</div>
            </div>
            <div>
              <div className="dsw-muted">会话钱包 Token</div>
              <div className="dsw-metric-val" style={{ fontSize: 13 }}>{session?.totalTokens ? `${(session.totalTokens / 1000).toFixed(1)}K` : '0'}</div>
            </div>
            <div>
              <div className="dsw-muted">估算费用</div>
              <div className="dsw-metric-val" style={{ fontSize: 13 }}>{session?.costDisplay || '$0.0000'}</div>
            </div>
          </div>
        </div>

        <div className="dsw-surface-card dsw-plugin-stack">
          <span className="dsw-card-title">快捷互动</span>
          <div className="dsw-row-gap" style={{ flexWrap: 'wrap' }}>
            <button type="button" className="dsw-btn-primary" onClick={() => feedSnack('fish')}><Zap size={13} /> 喂小鱼干</button>
            <button type="button" className="dsw-btn-secondary" onClick={() => feedSnack('coffee')}>☕ 冰美式</button>
            <button type="button" className="dsw-btn-secondary" onClick={() => playCube()}><Sparkles size={13} /> 玩魔方</button>
            <button type="button" className="dsw-btn-secondary" onClick={() => triggerWalk()}><Play size={13} /> 溜达</button>
            <button type="button" className="dsw-ghost-sm" onClick={() => toggleSleep()}><Clock size={13} /> {store.action === 'sleep' ? '叫醒' : '打盹'}</button>
            <button type="button" className="dsw-ghost-sm" onClick={() => resetCorner()}><RefreshCw size={13} /> 归位</button>
          </div>
          <div className="dsw-row-gap">
            <input
              className="dsw-input"
              value={chatInput}
              onChange={(e: any) => setChatInput(e.target.value)}
              onKeyDown={(e: any) => e.key === 'Enter' && sendChat()}
              placeholder="陪蓝胖鱼唠两句（/开头可填入输入框）…"
            />
            <button type="button" className="dsw-icon-btn" onClick={sendChat} title="发送"><MessageSquare size={14} /></button>
          </div>
        </div>

        <div className="dsw-surface-card dsw-plugin-stack">
          <div className="dsw-row-between">
            <span className="dsw-card-title"><Settings size={13} style={{ verticalAlign: '-2px', marginRight: 4 }} />桌面悬浮设置</span>
            <span className="dsw-muted" style={{ fontSize: 11.5 }}>
              投喂 {store.state.snacksFed} · 摸头 {store.state.pokes} · 甩飞 {store.state.throws}
            </span>
          </div>
          <label className="dsw-row-between" style={{ fontSize: 12.5, cursor: 'pointer' }}>
            <span>显示桌面悬浮蓝胖鱼</span>
            <input type="checkbox" checked={store.state.visible} onChange={(e: any) => updateState({ visible: e.target.checked })} />
          </label>
          <label className="dsw-row-between" style={{ fontSize: 12.5, cursor: 'pointer' }}>
            <span>闲暇自动巡游溜达</span>
            <input type="checkbox" checked={store.state.autoWalk} onChange={(e: any) => updateState({ autoWalk: e.target.checked })} />
          </label>
          <label className="dsw-row-between" style={{ fontSize: 12.5, cursor: 'pointer' }}>
            <span>开启拖拽抛掷反弹物理</span>
            <input type="checkbox" checked={store.state.physics} onChange={(e: any) => updateState({ physics: e.target.checked })} />
          </label>
          <label className="dsw-row-between" style={{ fontSize: 12.5 }}>
            <span>体型缩放 ({Math.round(store.state.scale * 100)}%)</span>
            <input
              type="range" min="70" max="140" step="10"
              value={Math.round(store.state.scale * 100)}
              onChange={(e: any) => updateState({ scale: Number(e.target.value) / 100 })}
            />
          </label>
        </div>
      </div>
    )
  }

  ctx.slots.register(
    { name: 'shell.overlay', id: 'floating', title: '蓝色大肥鱼悬浮层', order: 60 },
    FloatingPetOverlay,
  )
  ctx.slots.register(
    { name: 'sidebar.right.tab', id: 'panel', title: '桌宠', icon: Sparkles, order: 60 },
    PetControlPanel,
  )

  return () => {
    if (actionTimer) clearTimeout(actionTimer)
    if (saveTimer) clearTimeout(saveTimer)
    listeners.clear()
    cmdListeners.clear()
    document.getElementById(STYLE_ID)?.remove()
  }
}
