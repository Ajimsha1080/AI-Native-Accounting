import { NextRequest, NextResponse } from 'next/server';

function getBackendBaseUrl(): string {
  const url = process.env.BACKEND_API_URL;
  if (!url) {
    throw new Error('BACKEND_API_URL environment variable is required.');
  }
  return url;
}

const STRIPPED_HEADERS = ['x-tenant-id', 'x-user-id', 'x-entity-id', 'host'];

/**
 * Pure Next.js Proxy Forwarder:
 * Forwards authenticated requests from Next.js to the Python FastAPI backend.
 * Never injects identity headers and strips any client-supplied identity headers.
 */
export async function proxyToPythonBackend(request: NextRequest): Promise<NextResponse> {
  let backendBaseUrl: string;
  try {
    backendBaseUrl = getBackendBaseUrl();
  } catch (err: any) {
    return NextResponse.json(
      { success: false, code: 'MISCONFIGURED_PROXY', detail: err.message },
      { status: 500 }
    );
  }

  const targetUrl = new URL(request.nextUrl.pathname + request.nextUrl.search, backendBaseUrl);

  const headers = new Headers(request.headers);
  const clientHost = request.headers.get('host');
  if (clientHost) {
    headers.set('X-Forwarded-Host', clientHost);
  }
  headers.set('X-Forwarded-Proto', request.nextUrl.protocol.replace(':', '') || 'http');

  for (const h of STRIPPED_HEADERS) {
    headers.delete(h);
  }

  const forwardHeaders: Record<string, string> = {};
  headers.forEach((value, key) => {
    forwardHeaders[key] = value;
  });

  const method = request.method.toUpperCase();
  const init: RequestInit = {
    method,
    headers: forwardHeaders,
    redirect: 'manual'
  };

  if (method !== 'GET' && method !== 'HEAD') {
    try {
      const body = await request.arrayBuffer();
      if (body.byteLength > 0) {
        init.body = body;
      }
    } catch {
      // Body already read or empty
    }
  }

  try {
    const upstreamRes = await fetch(targetUrl.toString(), init);

    const responseHeaders = new Headers(upstreamRes.headers);
    responseHeaders.delete('content-encoding');

    const resBody = await upstreamRes.arrayBuffer();
    return new NextResponse(resBody, {
      status: upstreamRes.status,
      statusText: upstreamRes.statusText,
      headers: responseHeaders
    });
  } catch (err: any) {
    return NextResponse.json(
      {
        success: false,
        code: 'BACKEND_UNAVAILABLE',
        message: `FastAPI Python backend unavailable: ${err.message}`
      },
      { status: 503 }
    );
  }
}
