import React from 'react'
import ReactDOM from 'react-dom/client'
import './styles/theme.css'
import './styles/workspace.css'
import './styles/chat.css'
import { App } from './App'
import { GitWindowApp } from './components/git/GitWindow'

const isGitWindow = new URLSearchParams(window.location.search).get('pixGit') === '1'

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    {isGitWindow ? <GitWindowApp /> : <App />}
  </React.StrictMode>
)
