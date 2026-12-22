/* hash 路由（手写约 30 行，不引 vue-router）
   chars（角色档案馆）+ mods（模组档案馆，读档面板独立视图化）+ settings */
"use strict";

const ROUTES = ["home", "new", "game", "chars", "mods", "settings"];

function currentHashView() {
  const h = location.hash.replace(/^#\/?/, "").split("?")[0];
  return ROUTES.includes(h) ? h : null;
}

function initRouter() {
  if (!currentHashView()) location.replace("#/home");
  store.currentView = currentHashView() || "home";
  window.addEventListener("hashchange", () => {
    const v = currentHashView();
    if (v) store.currentView = v;
  });
}
