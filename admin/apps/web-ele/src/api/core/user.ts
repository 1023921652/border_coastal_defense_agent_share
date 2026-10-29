import type { UserInfo } from '@vben/types';

import { requestClient } from '#/api/request';

/** GET /auth/me 原始返回（backend snake_case） */
interface MeResult {
  avatar_url: null | string;
  display_name: null | string;
  enterprise_id: null | number;
  enterprise_name: null | string;
  roles: Array<{ id: number; is_builtin: boolean; name: string }>;
  scopes: string[];
  user_id: number;
  username: string;
}

/** 获取用户信息并适配为 vben UserInfo */
export async function getUserInfoApi(): Promise<UserInfo> {
  const me = await requestClient.get<MeResult>('/auth/me');
  return {
    avatar: me.avatar_url ?? '',
    desc: me.enterprise_name ?? '',
    homePath: '/home',
    realName: me.display_name || me.username,
    roles: me.roles.map((role) => role.name),
    token: '',
    userId: String(me.user_id),
    username: me.username,
  };
}
