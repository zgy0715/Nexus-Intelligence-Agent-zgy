/**
 * 产品级外壳 — 顶部品牌栏（命令搜索 + 模型状态 + 主题切换）+ 水平导航标签。
 * 参考 Vercel / Linear 的顶栏式信息架构：内容区全宽、导航一眼可见、
 * 键盘优先（Ctrl+K）。路由切换带轻量过渡。
 */

import { NavLink, Outlet, useLocation } from "react-router-dom";
import { AnimatePresence, motion } from "motion/react";
import { useEffect, useState } from "react";
import {
  Bot,
  Globe,
  MessageSquare,
  Database,
  Activity,
  Settings,
  Sparkles,
  CalendarClock,
  Home,
  ListChecks,
  Radar,
  Menu,
  X,
} from "lucide-react";
import { CommandPalette } from "./CommandPalette";
import { ModelChip } from "./ModelChip";
import { ServiceNotice } from "./ServiceNotice";
import { ProjectSwitcher } from "./ProjectSwitcher";
import { useStore, THEMES } from "../store";
import { usePageTitle } from "@/hooks/usePageTitle";
import { cn } from "@/lib/utils";

// 路由 → 标签页标题（LandingPage 不经过 Layout，标题保持默认）
const PAGE_TITLES: Record<string, string> = {
  "/agent": "自主 Agent",
  "/crawl": "批量爬取",
  "/schedules": "定时采集",
  "/qa": "语义问答",
  "/data": "数据浏览",
  "/tasks": "任务中心",
  "/topics": "主题订阅",
  "/monitor": "任务监控",
  "/settings": "系统设置",
};

interface NavItem {
  to: string;
  icon: React.ElementType;
  label: string;
  end?: boolean;
}

const NAV_ITEMS: NavItem[] = [
  { to: "/", icon: Home, label: "首页", end: true },
  { to: "/agent", icon: Bot, label: "自主 Agent", end: true },
  { to: "/crawl", icon: Globe, label: "批量爬取" },
  { to: "/schedules", icon: CalendarClock, label: "定时采集" },
  { to: "/qa", icon: MessageSquare, label: "语义问答" },
  { to: "/data", icon: Database, label: "数据浏览" },
  { to: "/tasks", icon: ListChecks, label: "任务中心" },
  { to: "/topics", icon: Radar, label: "主题订阅" },
  { to: "/monitor", icon: Activity, label: "任务监控" },
  { to: "/settings", icon: Settings, label: "系统设置" },
];

function ThemeSwitcher() {
  const theme = useStore((s) => s.theme);
  const setTheme = useStore((s) => s.setTheme);
  return (
    <div
      className="inline-flex items-center rounded-full border border-border bg-secondary/60 p-0.5"
      role="radiogroup"
      aria-label="设计主题"
    >
      {THEMES.map((t) => (
        <button
          key={t.key}
          role="radio"
          aria-checked={theme === t.key}
          title={`${t.label} · ${t.hint}`}
          onClick={() => setTheme(t.key)}
          className={cn(
            "rounded-full px-2.5 py-1 text-[11px] font-medium transition-all duration-200",
            theme === t.key
              ? "bg-card text-foreground shadow-sm"
              : "text-muted-foreground hover:text-foreground",
          )}
        >
          {t.label}
        </button>
      ))}
    </div>
  );
}

export default function Layout() {
  const location = useLocation();
  const [mobileNavOpen, setMobileNavOpen] = useState(false);

  useEffect(() => {
    if (!mobileNavOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setMobileNavOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [mobileNavOpen]);

  // 路由级标签页标题；任务详情页归入"任务详情"
  const title = location.pathname.startsWith("/tasks/") ? "任务详情" : PAGE_TITLES[location.pathname];
  usePageTitle(title);

  return (
    <div className="flex h-screen flex-col overflow-hidden bg-background">
      {/* 顶栏：品牌 + 命令搜索 + 状态 + 主题 */}
      <header className="shrink-0 border-b border-border bg-card/70 backdrop-blur-md">
        <div className="mx-auto flex h-14 max-w-[1440px] items-center gap-3 px-4 lg:px-8">
          <NavLink to="/" className="flex items-center gap-2.5">
            <span className="brand-mark flex h-8 w-8 items-center justify-center rounded-lg">
              <Sparkles size={16} className="text-brand-foreground" />
            </span>
            <span className="hidden flex-col leading-tight md:flex">
              <span className="text-sm font-bold tracking-tight text-foreground">NIA</span>
              <span className="text-[10px] text-muted-foreground">Nexus Intelligence Agent</span>
            </span>
          </NavLink>

          <div className="ml-auto flex items-center gap-1.5 sm:gap-2">
            <ProjectSwitcher />
            <div className="hidden sm:block"><ModelChip /></div>
            <div className="hidden xs:block sm:block">
              <ThemeSwitcher />
            </div>
            <button
              type="button"
              aria-label={mobileNavOpen ? "关闭导航" : "打开导航"}
              aria-expanded={mobileNavOpen}
              onClick={() => setMobileNavOpen((v) => !v)}
              className="flex h-9 w-9 items-center justify-center rounded-lg border border-border text-muted-foreground lg:hidden"
            >
              {mobileNavOpen ? <X className="h-4 w-4" /> : <Menu className="h-4 w-4" />}
            </button>
          </div>
        </div>

        {/* 水平导航标签（桌面）/ 抽屉（窄屏） */}
        <nav className="mx-auto hidden max-w-[1440px] px-4 lg:block lg:px-8">
          {/* 保留滚动条：窄一些的桌面宽度下后几个标签仍可横向滚动发现 */}
          <div className="-mb-px flex gap-1 overflow-x-auto pb-0.5">
            {NAV_ITEMS.map((item) => (
              <NavLink
                key={item.to}
                to={item.to}
                end={item.end}
                className={({ isActive }) =>
                  cn(
                    "flex shrink-0 items-center gap-1.5 border-b-2 px-3 py-2.5 text-[13px] transition-colors duration-150",
                    isActive
                      ? "border-brand font-medium text-foreground"
                      : "border-transparent text-muted-foreground hover:border-border hover:text-foreground",
                  )
                }
              >
                <item.icon size={15} className="shrink-0" />
                {item.label}
              </NavLink>
            ))}
          </div>
        </nav>
        {mobileNavOpen && (
          <nav className="border-t border-border bg-card px-3 pb-3 pt-1 lg:hidden" aria-label="移动导航">
            <div className="grid grid-cols-2 gap-1">
              {NAV_ITEMS.map((item) => (
                <NavLink
                  key={item.to}
                  to={item.to}
                  end={item.end}
                  onClick={() => setMobileNavOpen(false)}
                  className={({ isActive }) =>
                    cn(
                      "flex min-h-11 items-center gap-2 rounded-lg px-3 text-sm transition-colors",
                      isActive ? "bg-accent font-medium text-foreground" : "text-muted-foreground hover:text-foreground",
                    )
                  }
                >
                  <item.icon size={16} className="shrink-0" />
                  {item.label}
                </NavLink>
              ))}
            </div>
          </nav>
        )}
        <ServiceNotice />
      </header>

      <CommandPalette />

      {/* 内容区：路由过渡 */}
      <AnimatePresence mode="wait" initial={false}>
        <motion.main
          key={location.pathname}
          initial={{ opacity: 0, y: 8 }}
          animate={{ opacity: 1, y: 0 }}
          exit={{ opacity: 0, y: -4 }}
          transition={{ duration: 0.18, ease: "easeOut" }}
          className="flex-1 overflow-auto"
        >
          <Outlet />
        </motion.main>
      </AnimatePresence>
    </div>
  );
}
