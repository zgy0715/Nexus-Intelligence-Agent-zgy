import { lazy, Suspense } from "react";
import { Routes, Route } from "react-router-dom";
import Layout from "./components/Layout";
import ErrorBoundary from "./components/ErrorBoundary";
import { Skeleton } from "./components/ui/Skeleton";

// 路由级代码分割：首屏只加载介绍首页，其余页面按需拉取
const LandingPage = lazy(() => import("./pages/LandingPage"));
const AgentPage = lazy(() => import("./pages/AgentPage"));
const CrawlPage = lazy(() => import("./pages/CrawlPage"));
const SchedulesPage = lazy(() => import("./pages/SchedulesPage"));
const QueryPage = lazy(() => import("./pages/QueryPage"));
const DataPage = lazy(() => import("./pages/DataPage"));
const MonitorPage = lazy(() => import("./pages/MonitorPage"));
const SettingsPage = lazy(() => import("./pages/SettingsPage"));
const TasksPage = lazy(() => import("./pages/TasksPage"));
const TaskDetailPage = lazy(() => import("./pages/TaskDetailPage"));
const TopicsPage = lazy(() => import("./pages/TopicsPage"));
const NotFoundPage = lazy(() => import("./pages/NotFoundPage"));

function PageFallback() {
  return (
    <div className="mx-auto max-w-7xl space-y-4 p-6">
      <Skeleton className="h-10 w-64" />
      <Skeleton className="h-48 w-full" />
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <Skeleton className="h-72 lg:col-span-2" />
        <Skeleton className="h-72" />
      </div>
    </div>
  );
}

export default function App() {
  return (
    <ErrorBoundary>
      <Routes>
        <Route
          path="/"
          element={
            <Suspense fallback={null}>
              <LandingPage />
            </Suspense>
          }
        />
        <Route element={<Layout />}>
          <Route path="*" element={<Suspense fallback={<PageFallback />}><NotFoundPage /></Suspense>} />
          <Route
            path="/agent"
            element={
              <Suspense fallback={<PageFallback />}>
                <AgentPage />
              </Suspense>
            }
          />
          <Route
            path="/crawl"
            element={
              <Suspense fallback={<PageFallback />}>
                <CrawlPage />
              </Suspense>
            }
          />
          <Route
            path="/tasks"
            element={
              <Suspense fallback={<PageFallback />}>
                <TasksPage />
              </Suspense>
            }
          />
          <Route
            path="/tasks/:taskId"
            element={
              <Suspense fallback={<PageFallback />}>
                <TaskDetailPage />
              </Suspense>
            }
          />
          <Route
            path="/schedules"
            element={
              <Suspense fallback={<PageFallback />}>
                <SchedulesPage />
              </Suspense>
            }
          />
          <Route
            path="/qa"
            element={
              <Suspense fallback={<PageFallback />}>
                <QueryPage />
              </Suspense>
            }
          />
          <Route
            path="/data"
            element={
              <Suspense fallback={<PageFallback />}>
                <DataPage />
              </Suspense>
            }
          />
          <Route
            path="/topics"
            element={
              <Suspense fallback={<PageFallback />}>
                <TopicsPage />
              </Suspense>
            }
          />
          <Route
            path="/monitor"
            element={
              <Suspense fallback={<PageFallback />}>
                <MonitorPage />
              </Suspense>
            }
          />
          <Route
            path="/settings"
            element={
              <Suspense fallback={<PageFallback />}>
                <SettingsPage />
              </Suspense>
            }
          />
        </Route>
      </Routes>
    </ErrorBoundary>
  );
}
