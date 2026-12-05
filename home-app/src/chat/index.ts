import { HttpChatSource } from './http';
import { MockChatSource, type ChatScenario } from './mock';
import type { ChatSource } from './types';
import { isLive } from '../mode';
/** `?source=http` → backend proxy (dev: the mock server in server/mock-api.ts); otherwise the in-browser mock with `?chat=<scenario>`. */
export function createChatSource(q = new URLSearchParams(location.search)): ChatSource {
  return isLive() ? new HttpChatSource() : new MockChatSource((q.get('chat') as ChatScenario) || 'default');
}
export * from './types';
