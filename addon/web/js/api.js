/**
 * HTTP helper: resolves URLs against the Home Assistant Ingress prefix.
 */

// Base URL resolution supporting Home Assistant Ingress dynamic subpaths
export const INGRESS_PREFIX = window.location.pathname.endsWith('/')
  ? window.location.pathname
  : window.location.pathname + '/';

export async function apiCall(endpoint, options = {}) {
  const cleanEndpoint = endpoint.replace(/^\/+/, '');
  const url = `${INGRESS_PREFIX}${cleanEndpoint}`;
  const defaultHeaders = {
    'Accept': 'application/json',
  };
  if (options.body && typeof options.body === 'string') {
    defaultHeaders['Content-Type'] = 'application/json';
  }
  const response = await fetch(url, {
    ...options,
    headers: {
      ...defaultHeaders,
      ...(options.headers || {}),
    },
  });
  if (!response.ok) {
    const errorText = await response.text();
    let errorJson = null;
    try {
      errorJson = JSON.parse(errorText);
    } catch (e) {}
    throw new Error((errorJson && errorJson.error) || errorJson?.message || `HTTP ${response.status}: ${errorText}`);
  }
  return response.json();
}
