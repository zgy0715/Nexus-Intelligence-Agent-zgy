import type { ReactNode } from "react";
import { Link, useInRouterContext } from "react-router-dom";

/** 指向任务详情页的链接；脱离 Router 渲染（单测/嵌入场景）时降级为普通 <a>。 */
export function TaskLink({ id, className, children }: { id: string; className?: string; children: ReactNode }) {
  const inRouter = useInRouterContext();
  const to = `/tasks/${encodeURIComponent(id)}`;
  if (inRouter) {
    return (
      <Link to={to} className={className}>
        {children}
      </Link>
    );
  }
  return (
    <a href={to} className={className}>
      {children}
    </a>
  );
}
