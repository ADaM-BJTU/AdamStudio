import { lazy, Suspense, useEffect } from 'react'
import { Route, Routes, useLocation, Navigate } from 'react-router-dom'
import { Navbar } from './components/layout/Navbar'
import { Footer } from './components/layout/Footer'
import Home from './pages/Home'
import Report from './pages/Report'
import NotFound from './pages/NotFound'

const Docs = lazy(() => import('./pages/Docs'))

/** 路由切换时：有 #hash 就滚到对应区块，否则回到顶部。 */
function ScrollManager() {
  const { pathname, hash, key } = useLocation()
  useEffect(() => {
    if (hash) {
      const id = ['#workflow', '#demo', '#platform', '#features', '#assistant'].includes(hash)
        ? 'editor'
        : decodeURIComponent(hash.slice(1))
      // 等新页面渲染完再滚动
      const t = window.setTimeout(() => document.getElementById(id)?.scrollIntoView({ behavior: 'auto' }), 60)
      return () => window.clearTimeout(t)
    }
    window.scrollTo({ top: 0, behavior: 'instant' })
  }, [pathname, hash, key])
  return null
}

export default function App() {
  const { pathname, hash } = useLocation()
  if (pathname.startsWith('/docs'))
    return (
      <Suspense>
        <Routes>
          <Route path="/docs/zh/:slug" element={<Docs />} />
          <Route path="*" element={<Navigate replace to="/docs/zh/start" />} />
        </Routes>
      </Suspense>
    )
  if (pathname === '/' && hash === '#guide') return <Navigate replace to="/docs/zh/start" />
  return (
    <div className="grain relative min-h-screen overflow-x-clip">
      <ScrollManager />
      <Navbar />
      <main>
        <Routes>
          <Route path="/" element={<Home />} />
          <Route path="/report" element={<Report />} />
          <Route path="*" element={<NotFound />} />
        </Routes>
      </main>
      <Footer />
    </div>
  )
}
