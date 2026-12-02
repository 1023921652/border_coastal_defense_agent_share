import type { RouteRecordRaw } from 'vue-router';

const BasicLayout = () => import('#/layouts/basic.vue');
const HomePage = () => import('#/views/home/index.vue');

const routes: RouteRecordRaw[] = [
  {
    path: '/home',
    name: 'Home',
    component: BasicLayout,
    meta: {
      hideChildrenInMenu: true,
      icon: 'lucide:radar',
      title: '智能体透视',
    },
    redirect: '/home/index',
    children: [
      {
        path: 'index',
        name: 'HomePage',
        component: HomePage,
        meta: {
          title: '智能体透视',
        },
      },
    ],
  },
];

export default routes;
