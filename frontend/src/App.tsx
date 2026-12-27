import { BrowserRouter, Route, Routes } from 'react-router-dom'
import Layout from './components/Layout'
import { Spinner, ToastProvider } from './components/ui'
import { AuthProvider, useAuth } from './lib/auth'
import { RecordingProvider } from './lib/recording'
import Dictate from './pages/Dictate'
import Dictionary from './pages/Dictionary'
import Friends from './pages/Friends'
import Join from './pages/Join'
import Login from './pages/Login'
import MeetingPage from './pages/MeetingPage'
import Record from './pages/Record'
import Settings from './pages/Settings'
import Templates from './pages/Templates'
import Today from './pages/Today'
import Welcome from './pages/Welcome'

function Gate() {
  const { ready, signedIn, me } = useAuth()
  if (!ready)
    return (
      <div className="grid min-h-dvh place-items-center">
        <Spinner />
      </div>
    )
  if (!signedIn) return <Login />
  return (
    <RecordingProvider>
      <Routes>
        <Route element={<Layout />}>
          <Route index element={<Today />} />
          <Route path="dictate" element={<Dictate />} />
          <Route path="record" element={<Record />} />
          <Route path="meetings/:id" element={<MeetingPage />} />
          <Route path="dictionary" element={<Dictionary />} />
          <Route path="templates" element={<Templates />} />
          <Route path="settings" element={<Settings />} />
          <Route path="welcome" element={<Welcome />} />
          {me?.role === 'owner' && <Route path="friends" element={<Friends />} />}
          <Route path="*" element={<Today />} />
        </Route>
      </Routes>
    </RecordingProvider>
  )
}

export default function App() {
  return (
    <BrowserRouter>
      <ToastProvider>
        <AuthProvider>
          <Routes>
            <Route path="/join" element={<Join />} />
            <Route path="*" element={<Gate />} />
          </Routes>
        </AuthProvider>
      </ToastProvider>
    </BrowserRouter>
  )
}
