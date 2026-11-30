// api.ts - API utility functions with JWT token handling

const API_BASE_URL = import.meta.env.VITE_API_URL;

/**
 * Get stored JWT token from localStorage
 */
export function getAuthToken(): string | null {
  return localStorage.getItem('access_token');
}

/**
 * Get stored user email from localStorage
 */
export function getUserEmail(): string | null {
  return localStorage.getItem('user_email');
}

/**
 * Check if user is authenticated
 */
export function isAuthenticated(): boolean {
  const token = getAuthToken();
  if (!token) return false;

  // Optional: Check if token is expired
  try {
    const payload = JSON.parse(atob(token.split('.')[1]));
    const expiry = payload.exp * 1000; // Convert to milliseconds
    return Date.now() < expiry;
  } catch {
    return false;
  }
}

/**
 * Clear authentication data (logout)
 */
export function clearAuth(): void {
  localStorage.removeItem('access_token');
  localStorage.removeItem('token_type');
  localStorage.removeItem('user_email');
}

/**
 * Get authorization headers with JWT token
 * @param includeContentType - Whether to include Content-Type header (false for FormData)
 */
export function getAuthHeaders(includeContentType: boolean = true): HeadersInit {
  const token = getAuthToken();
  const headers: HeadersInit = {};

  // Only add Content-Type for JSON requests, not for FormData
  if (includeContentType) {
    headers['Content-Type'] = 'application/json';
  }

  if (token) {
    headers['Authorization'] = `Bearer ${token}`;
  }

  return headers;
}

/**
 * Fetch wrapper with automatic token handling
 */
export async function authenticatedFetch(
  endpoint: string,
  options: RequestInit = {}
): Promise<Response> {
  const url = `${API_BASE_URL}${endpoint}`;
  
  // Check if body is FormData
  const isFormData = options.body instanceof FormData;
  const headers = getAuthHeaders(!isFormData);

  const response = await fetch(url, {
    ...options,
    headers: {
      ...headers,
      ...options.headers,
    },
  });

  // If unauthorized, clear auth and redirect to login
  if (response.status === 401) {
    clearAuth();
    window.location.href = '/';
  }

  return response;
}

/**
 * API service functions
 */
export const api = {
  // Auth endpoints
  auth: {
    login: async (email: string, password: string) => {
      const response = await fetch(`${API_BASE_URL}/auth/login`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email, password }),
      });
      return response;
    },

    changePassword: async (email: string, currentPassword: string, newPassword: string) => {
      const response = await fetch(`${API_BASE_URL}/auth/change-password`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email, currentPassword, newPassword }),
      });
      return response;
    },

    getCurrentUser: async () => {
      return authenticatedFetch('/auth/me');
    },

    logout: async () => {
      const response = await authenticatedFetch('/auth/logout', {
        method: 'POST',
      });
      clearAuth();
      return response;
    },
  },

  // Invoice endpoints
  invoices: {
    /**
     * Analyze multiple invoice images (PNG, JPG, JPEG)
     * Returns SSE stream with progress updates
     * Rate limit: 3 requests per minute
     */
    analyzeInvoices: async (files: File[]) => {
      const formData = new FormData();
      files.forEach((file) => {
        formData.append('files', file);
      });

      return authenticatedFetch('/analyze-invoices', {
        method: 'POST',
        body: formData,
      });
    },

    /**
     * Save extracted invoices to database
     * Automatically associates with authenticated user
     * Rate limit: 10 requests per minute
     */
    save: async (invoices: any[]) => {
      return authenticatedFetch('/save-invoices', {
        method: 'POST',
        body: JSON.stringify({ invoices }),
      });
    },
  },

  // Bank statement endpoints
  bankStatements: {
    /**
     * Analyze bank statement PDF and extract tables
     * Returns cache_id for later download
     * Rate limit: 20 requests per minute
     */
    analyzeBanks: async (file: File, aiMode: boolean = true) => {
      const formData = new FormData();
      formData.append('file', file);
      formData.append('ai_mode', aiMode.toString());

      return authenticatedFetch('/analyze-bank-statement', {
        method: 'POST',
        body: formData,
      });
    },

    /**
     * Download Excel file from cached bank statement data
     * Rate limit: 30 requests per minute
     */
    downloadExcel: async (cacheId: string) => {
      const formData = new FormData();
      formData.append('cache_id', cacheId);

      return authenticatedFetch('/download-excel', {
        method: 'POST',
        body: formData,
      });
    },

    /**
     * Save bank statement Excel file to Google Drive
     * Organized by: Root / {bank_name} / {user_email} / {filename}
     * Rate limit: 10 requests per minute
     */
    save: async (file: File, bankName: string) => {
      const formData = new FormData();
      formData.append('file', file);
      formData.append('bank_name', bankName);

      return authenticatedFetch('/save-bank-statement', {
        method: 'POST',
        body: formData,
      });
    },
  },

  // Health check
  health: async () => {
    return fetch(`${API_BASE_URL}/health`);
  },
};

/**
 * Handle API errors consistently
 */
export async function handleApiError(response: Response): Promise<string> {
  try {
    const data = await response.json();
    return data.detail || 'Une erreur est survenue';
  } catch {
    return `Erreur ${response.status}: ${response.statusText}`;
  }
}

/**
 * Hook to check authentication on app load
 */
export function checkAuthOnLoad(): boolean {
  if (!isAuthenticated()) {
    clearAuth();
    return false;
  }
  return true;
}