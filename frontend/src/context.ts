import { inject, type InjectionKey } from 'vue';
import type { FlowSession } from './session';
export const flowKey:InjectionKey<FlowSession>=Symbol('flow-session');
export function useFlow(){const s=inject(flowKey);if(!s)throw Error('工作区未初始化');return s;}
