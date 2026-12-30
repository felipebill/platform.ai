import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'
import AgentEditor from './pages/AgentEditor.vue'
import AgentList from './pages/AgentList.vue'
import AgentResults from './pages/AgentResults.vue'
import ApprovalList from './pages/ApprovalList.vue'
import ConversationPage from './pages/ConversationPage.vue'
import NotFound from './pages/NotFound.vue'
import QueuePage from './pages/QueuePage.vue'
import RunList from './pages/RunList.vue'
import RunPage from './pages/RunPage.vue'
import WriteList from './pages/WriteList.vue'

export const routes: RouteRecordRaw[] = [
  { path: '/', component: RunList, meta: { title: 'Runs' } },
  { path: '/runs/:id', component: RunPage, props: true, meta: { title: 'Run' } },
  { path: '/runs/:id/conversation', component: ConversationPage, props: true, meta: { title: 'Conversation' } },
  { path: '/queue', component: QueuePage, meta: { title: 'Queue' } },
  { path: '/approvals', component: ApprovalList, meta: { title: 'Approvals' } },
  { path: '/agents', component: AgentList, meta: { title: 'Agents' } },
  { path: '/agents/new', component: AgentEditor, meta: { title: 'New agent' } },
  { path: '/agents/:name/edit', component: AgentEditor, props: true, meta: { title: 'Edit an agent' } },
  { path: '/agents/:name/results', component: AgentResults, props: true, meta: { title: 'Results' } },
  { path: '/writes', component: WriteList, meta: { title: 'Writes' } },
  { path: '/:path(.*)*', component: NotFound, meta: { title: 'Not found' } },
]

export const router = createRouter({ history: createWebHistory(), routes })

router.afterEach((to) => {
  document.title = `${to.meta.title}, platform.ai`
})
