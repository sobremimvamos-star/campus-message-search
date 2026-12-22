import { createRouter, createWebHashHistory } from 'vue-router'

/**
 * 路由。
 *
 * ⚠️ 用 hash 模式（#/inbox）而不是 history 模式。
 *    打包后前端由 FastAPI 静态托管，history 模式需要后端把所有
 *    未知路径都回退到 index.html —— 那会和 /api/** 的路由规则纠缠。
 *    hash 模式零配置、刷新不 404，桌面壳（pywebview）里也更稳。
 */
const routes = [
  { path: '/', redirect: '/inbox' },
  {
    path: '/inbox',
    name: 'inbox',
    component: () => import('@/views/Inbox.vue'),
    meta: { title: '收件箱' },
  },
  {
    path: '/captures',
    name: 'captures',
    component: () => import('@/views/Captures.vue'),
    meta: { title: '待分配任务' },
  },
  {
    path: '/calendar',
    name: 'calendar',
    component: () => import('@/views/Calendar.vue'),
    meta: { title: '日历任务' },
  },
  {
    path: '/login',
    name: 'login',
    component: () => import('@/components/LoginGate.vue'),
    meta: { title: '登录' },
  },
  {
    path: '/import',
    name: 'import',
    component: () => import('@/views/Import.vue'),
    meta: { title: '手动粘贴导入' },
  },
  {
    path: '/review',
    name: 'review',
    component: () => import('@/views/Review.vue'),
    meta: { title: '人工标注' },
  },
  {
    path: '/health',
    name: 'health',
    component: () => import('@/views/Health.vue'),
    meta: { title: '源健康看板' },
  },
  {
    path: '/sources',
    name: 'sources',
    component: () => import('@/views/Sources.vue'),
    meta: { title: '信息源管理' },
  },
  {
    path: '/settings',
    name: 'settings',
    component: () => import('@/views/Settings.vue'),
    meta: { title: '设置' },
  },
  { path: '/:pathMatch(.*)*', redirect: '/inbox' },
]

const router = createRouter({
  history: createWebHashHistory(),
  routes,
})

router.afterEach((to) => {
  document.title = to.meta?.title
    ? `${to.meta.title} · 校园消息检索`
    : '校园消息检索'
})

export default router
