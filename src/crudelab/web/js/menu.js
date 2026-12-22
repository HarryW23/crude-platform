// 前台的菜單（config/menu.yaml，接口 /menu）：標題欄的下拉菜單和指標看板共用，整個頁面只取一次。
import { api } from "./api.js";

let cache = null;
export const loadMenu = () => (cache ??= api("/menu").catch((e) => { cache = null; throw e; }));
