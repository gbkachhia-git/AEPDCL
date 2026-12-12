import { Suspense, lazy, useMemo } from 'react'
import { Navigate, Route, Routes, useLocation } from 'react-router-dom'
import { CssBaseline, ThemeProvider } from '@mui/material'
import { buildTheme } from './theme'
import { useUi } from './store/ui'
import { useAuth, usePermissions } from './store/auth'
import { Layout } from './components/Layout'
import { Loading } from './components/common'
import Login from './pages/Login'

const Dashboard = lazy(() => import('./pages/Dashboard'))
const Network = lazy(() => import('./pages/Network'))
const Telemetry = lazy(() => import('./pages/Telemetry'))
const Scenarios = lazy(() => import('./pages/Scenarios'))
const Switching = lazy(() => import('./pages/Switching'))
const History = lazy(() => import('./pages/History'))
const Integration = lazy(() => import('./pages/Integration'))
const Events = lazy(() => import('./pages/Events'))
const Users = lazy(() => import('./pages/Users'))

function Protected({ children }: { children: JSX.Element }) {
  const token = useAuth((s) => s.token)
  const loc = useLocation()
  if (!token) return <Navigate to="/login" replace state={{ from: loc.pathname }} />
  return children
}

function AdminOnly({ children }: { children: JSX.Element }) {
  const { isAdmin } = usePermissions()
  return isAdmin ? children : <Navigate to="/" replace />
}

export default function App() {
  const mode = useUi((s) => s.mode)
  const theme = useMemo(() => buildTheme(mode), [mode])
  return (
    <ThemeProvider theme={theme}>
      <CssBaseline />
      <Suspense fallback={<Loading />}>
        <Routes>
          <Route path="/login" element={<Login />} />
          <Route
            element={
              <Protected>
                <Layout />
              </Protected>
            }
          >
            <Route index element={<Dashboard />} />
            <Route path="network" element={<Network />} />
            <Route path="telemetry" element={<Telemetry />} />
            <Route path="telemetry/:assetId" element={<Telemetry />} />
            <Route path="scenarios" element={<Scenarios />} />
            <Route path="switching" element={<Switching />} />
            <Route path="history" element={<History />} />
            <Route path="integration" element={<Integration />} />
            <Route path="events" element={<Events />} />
            <Route
              path="users"
              element={
                <AdminOnly>
                  <Users />
                </AdminOnly>
              }
            />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Route>
        </Routes>
      </Suspense>
    </ThemeProvider>
  )
}
