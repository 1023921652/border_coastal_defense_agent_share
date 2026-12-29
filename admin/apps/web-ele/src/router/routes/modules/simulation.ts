import type { RouteRecordRaw } from 'vue-router';

const BasicLayout = () => import('#/layouts/basic.vue');
const SimulationPage = () => import('#/views/simulation/index.vue');

const routes: RouteRecordRaw[] = [
  {
    path: '/simulation',
    name: 'Simulation',
    component: BasicLayout,
    meta: {
      hideChildrenInMenu: true,
      icon: 'lucide:satellite-dish',
      title: '指控平台仿真',
    },
    redirect: '/simulation/index',
    children: [
      {
        path: 'index',
        name: 'SimulationPage',
        component: SimulationPage,
        meta: {
          title: '指控平台仿真',
        },
      },
    ],
  },
];

export default routes;
