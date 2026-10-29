import type { RouteRecordRaw } from 'vue-router';

const BasicLayout = () => import('#/layouts/basic.vue');
const HomePage = () => import('#/views/home/index.vue');

const routes: RouteRecordRaw[] = [
  {
    path: '/home',
    name: 'Home',
    component: BasicLayout,
    meta: {
      icon: 'lucide:home',
      title: '概览',
    },
    redirect: '/home/index',
    children: [
      {
        path: 'index',
        name: 'HomePage',
        component: HomePage,
        meta: {
          title: '概览',
        },
      },
    ],
  },
];

export default routes;
