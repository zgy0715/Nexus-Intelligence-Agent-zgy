import { Link } from "react-router-dom";
import { Button } from "@/components/ui/Button";

export default function NotFoundPage() {
  return <div className="mx-auto max-w-xl p-8 text-center">
    <p className="font-mono text-sm text-muted-foreground">404</p>
    <h1 className="my-3 text-2xl font-semibold">没有找到这个页面</h1>
    <p className="mb-6 text-sm text-muted-foreground">链接可能已失效，你可以返回控制台继续操作。</p>
    <Button asChild><Link to="/agent">返回控制台</Link></Button>
  </div>;
}
