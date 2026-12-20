/** FastAPI 的 detail 可能是字符串，也可能是字段校验错误数组。 */
export const SSE_RECONNECTING_MESSAGE = "连接不稳定，正在重连…";

export function apiErrorMessage(raw: string, status: number): string {
  try {
    const body = JSON.parse(raw) as { detail?: unknown };
    if (typeof body.detail === "string") return body.detail;
    if (Array.isArray(body.detail)) {
      const errors = body.detail.flatMap((item: unknown) => {
        if (!item || typeof item !== "object" || !("msg" in item) || typeof item.msg !== "string") return [];
        return [item.msg.replace(/^Value error,\s*/, "")];
      });
      if (errors.length) return errors.join("；");
    }
  } catch {
    // 网关可能返回 HTML，不把整页错误文档显示在提示中。
  }
  return status === 503 ? "服务暂不可用，请检查系统设置后重试" : `请求失败: HTTP ${status}`;
}
