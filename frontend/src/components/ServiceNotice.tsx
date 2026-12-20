import { Link } from "react-router-dom";
import { useServiceStatus } from "@/hooks/useServiceStatus";

export function ServiceNotice() {
  const query = useServiceStatus();
  if (query.isError) {
    return <div role="alert" className="px-4 pb-3 text-xs text-destructive">
      无法读取服务状态。<button className="ml-2 underline" onClick={() => query.refetch()}>重试</button>
    </div>;
  }
  if (!query.data) return null;
  const issues: string[] = [];
  if (!query.data.mysql?.connected) issues.push("数据库未连接，采集结果和聊天历史无法保存");
  if (!query.data.llm_provider?.connected) issues.push("主力模型离线，Agent 与问答可能无法运行");
  if (!query.data.redis?.connected) issues.push("Redis 未连接，事件历史持久化受限");
  if (!issues.length) return null;
  return (
    <div role="status" className="mx-auto max-w-[1440px] px-4 pb-3 text-xs leading-relaxed text-amber-700 dark:text-amber-400 lg:px-8">
      {issues.join("；")}。<Link to="/settings" className="ml-2 underline underline-offset-2">查看配置与恢复方法</Link>
    </div>
  );
}
