import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'
import NotFound from './pages/NotFound.vue'
import RunList from './pages/RunList.vue'

export const routes: RouteRecordRaw[] = [
  { path: '/', component: RunList, meta: { title: 'Runs' } },
  { path: '/:path(.*)*', component: NotFound, meta: { title: 'Not found' } },
]

export const router = createRouter({ history: createWebHistory(), routes })

router.afterEach((to) => {
  document.title = `${to.meta.title}, platform.ai`
})
