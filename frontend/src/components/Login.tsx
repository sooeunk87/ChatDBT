import { useState, type FormEvent } from 'react'
import { Database, Moon, Sun } from 'lucide-react'
import { Button } from './ui/button'
import { useWorkspaceChrome } from '@/lib/workspace'
import './login.css'

export default function Login() {
  const chrome = useWorkspaceChrome()
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const dark = chrome.settings.theme === 'dark'

  async function login(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!password || busy) return
    setBusy(true)
    setError('')
    try {
      const response = await fetch('/api/auth/login', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ password }),
      })
      if (response.ok) {
        window.location.replace('/')
        return
      }
      const body = await response.json()
      setError(typeof body.detail === 'string' ? body.detail : '로그인할 수 없습니다.')
    } catch {
      setError('서버에 연결할 수 없습니다. 잠시 후 다시 시도해 주세요.')
    } finally {
      setBusy(false)
    }
  }

  return <main className="login-page">
    <Button type="button" size="icon" variant="ghost" className="login-theme"
      aria-label={dark ? '라이트 모드로 전환' : '다크 모드로 전환'} onClick={chrome.toggleTheme}>
      {dark ? <Sun /> : <Moon />}
    </Button>
    <section className="login-card" aria-labelledby="login-title">
      <span className="brand-icon"><Database size={20} aria-hidden="true" /></span>
      <h1 id="login-title">ChatDBT</h1>
      <form onSubmit={event => void login(event)}>
        <label>접속 비밀번호<input type="password" autoComplete="current-password" maxLength={256}
          required value={password} onChange={event => setPassword(event.target.value)}
          aria-invalid={!!error} aria-describedby={error ? 'login-error' : undefined} /></label>
        {error && <p id="login-error" role="alert">{error}</p>}
        <Button type="submit" disabled={!password || busy}>{busy ? '확인 중…' : '접속'}</Button>
      </form>
    </section>
  </main>
}
