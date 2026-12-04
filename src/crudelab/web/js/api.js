// 所有後端調用都經過這裡。出錯時拋出帶中文訊息的 Error。
export async function api(path, options = {}) {
  const init = { ...options };
  if (init.json !== undefined) {
    init.body = JSON.stringify(init.json);
    init.headers = { ...init.headers, "Content-Type": "application/json" };       // 調用方另給的頭保留
    init.method ??= "POST";
  }
  const response = await fetch("/api" + path, init);
  const body = await response.json().catch(() => ({}));
  if (response.status === 401 && !path.startsWith("/auth/")) {
    // 登錄過期或被登出：回到登錄畫面
    window.dispatchEvent(new Event("crudelab:login-required"));
  }
  if (!response.ok) {
    // 回的不是 JSON、或沒有 detail（例如服務器內部出錯）：給一句看得懂的話，不要顯示「{}」
    const detail = body?.detail;
    throw new Error(typeof detail === "string" ? detail : detail != null ? JSON.stringify(detail) : `服務器出錯（HTTP ${response.status}）`);
  }
  return body;
}
