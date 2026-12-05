import type { StatusSource } from './types';
import { MockStatusSource, type Scenario } from './mock';
import { HttpStatusSource } from './http';
import { isLive } from '../mode';

/** `?source=http` uses the real proxy; otherwise mock with `?scenario=healthy|degraded|loading|error|stale|offline`. */
export function createSource(): StatusSource {
  const q = new URLSearchParams(location.search);
  if (isLive()) return new HttpStatusSource();
  return new MockStatusSource((q.get('scenario') as Scenario) || 'healthy');
}
export * from './types';
