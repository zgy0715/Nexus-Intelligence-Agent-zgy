import { useEffect, useState } from "react";
import { FolderKanban, Plus } from "lucide-react";
import { api, getApiProjectId, setApiProjectId } from "@/api/client";
import type { Project } from "@/types";
import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Input";

/** 顶部项目/知识库切换器（个人版多主题隔离）。切换后重载页面刷新所有查询。 */
export function ProjectSwitcher() {
  const [projects, setProjects] = useState<Project[]>([]);
  const [current, setCurrent] = useState(getApiProjectId() || "default");
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let alive = true;
    api.listProjects()
      .then((res) => {
        if (!alive) return;
        setProjects(res.projects);
        const stored = getApiProjectId() || "default";
        if (!res.projects.some((p) => p.id === stored) && res.projects.length > 0) {
          setApiProjectId("default");
          setCurrent("default");
        }
      })
      .catch(() => { /* 状态提示由 ServiceNotice 负责 */ });
    return () => { alive = false; };
  }, []);

  const switchTo = (id: string) => {
    if (id === current) return;
    setApiProjectId(id);
    setCurrent(id);
    window.location.reload();
  };

  const create = async () => {
    const trimmed = name.trim();
    if (!trimmed || busy) return;
    setBusy(true);
    try {
      const p = await api.createProject(trimmed);
      setApiProjectId(p.id);
      window.location.reload();
    } catch {
      setBusy(false);
    }
  };

  return (
    <div className="flex items-center gap-1">
      {creating ? (
        <div className="flex items-center gap-1">
          <Input
            aria-label="新知识库名称"
            value={name}
            onChange={(e) => setName(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") void create();
              if (e.key === "Escape") setCreating(false);
            }}
            placeholder="知识库名称"
            className="h-8 w-28 text-xs"
            autoFocus
          />
          <Button size="sm" variant="outline" className="h-8" onClick={create} disabled={!name.trim() || busy}>
            创建
          </Button>
          <Button size="sm" variant="ghost" className="h-8 px-2" onClick={() => setCreating(false)}>
            取消
          </Button>
        </div>
      ) : (
        <>
          <label className="flex items-center gap-1 rounded-lg border border-border bg-secondary/40 px-2 text-xs text-muted-foreground" title="当前项目/知识库（数据与问答按此隔离）">
            <FolderKanban className="h-3.5 w-3.5 shrink-0" />
            <span className="sr-only">当前知识库</span>
            <select
              aria-label="切换知识库"
              value={current}
              onChange={(e) => switchTo(e.target.value)}
              className="h-8 max-w-[110px] bg-transparent text-xs text-foreground outline-none sm:max-w-[150px]"
            >
              {(projects.length ? projects : [{ id: "default", name: "默认知识库" }]).map((p) => (
                <option key={p.id} value={p.id} className="bg-card text-foreground">
                  {p.name}
                </option>
              ))}
            </select>
          </label>
          <button
            type="button"
            onClick={() => setCreating(true)}
            title="新建知识库"
            aria-label="新建知识库"
            className="flex h-8 w-8 items-center justify-center rounded-lg border border-border text-muted-foreground transition hover:border-brand/40 hover:text-foreground"
          >
            <Plus className="h-3.5 w-3.5" />
          </button>
        </>
      )}
    </div>
  );
}
