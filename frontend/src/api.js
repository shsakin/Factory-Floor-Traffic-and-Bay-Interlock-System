const API_BASE = import.meta.env.VITE_API_BASE_URL || '/api';

export class ApiError extends Error {
  constructor(status, code, message) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

export async function api(path, options = {}) {
  let response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...options,
      headers: {
        ...(options.body ? { 'Content-Type': 'application/json' } : {}),
        ...options.headers,
      },
    });
  } catch (error) {
    throw new ApiError(0, 'BACKEND_OFFLINE', 'Backend unavailable. Retrying…');
  }

  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = body.error || body.detail?.error || {};
    throw new ApiError(
      response.status,
      error.code || 'REQUEST_FAILED',
      error.message || 'The request could not be completed.',
    );
  }
  return body;
}

export const sendJson = (path, body) =>
  api(path, { method: 'POST', body: JSON.stringify(body) });
