import React, { useState, useEffect } from 'react';
import IndexPage from './pages/Index';
import InvoiceAnalyzer from './pages/InvoiceAnalyzer';
import { api, isAuthenticated, clearAuth } from './utils/api';

export default function App() {
  const [isLoggedIn, setIsLoggedIn] = useState(isAuthenticated());

  const handleLogin = () => {
    setIsLoggedIn(true);
  };

  const handleLogout = async () => {
    try {
      await api.auth.logout();
    } catch (error) {
      console.error('Logout error:', error);
    } finally {
      clearAuth();
      setIsLoggedIn(false);
    }
  };

  return isLoggedIn ? (
    <InvoiceAnalyzer onLogout={handleLogout} />
  ) : (
    <IndexPage onLogin={handleLogin} />
  );
}