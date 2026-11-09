import { vi } from "vitest";

export type Routes = Record<string, unknown>;

export function stubFetch(routes: Routes) {
  const mock = vi.fn((url: string, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${url}`;
    if (!(key in routes)) {
      return Promise.resolve(
        new Response(JSON.stringify({ detail: `No route ${key}` }), {
          status: 404,
        }),
      );
    }
    const body = routes[key];
    const status = body instanceof Error ? 409 : 200;
    const payload = body instanceof Error ? { detail: body.message } : body;
    return Promise.resolve(new Response(JSON.stringify(payload), { status }));
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}
