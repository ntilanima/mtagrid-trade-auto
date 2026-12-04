import React from 'react';
import { createRoot } from 'react-dom/client';
import App from './App.jsx';
import './index.css';

createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);

// Register the service worker in a production build only.
//
// In development the worker would cache the Vite dev server's module graph, and
// a stale module is a bug that looks like a code change that "did not apply".
// The worker itself never caches API responses (see public/sw.js).
if (import.meta.env.PROD && 'serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/app/sw.js', { scope: '/app/' }).catch((error) => {
      // An unregisterable worker is not fatal: the console works without it.
      // eslint-disable-next-line no-console
      console.warn('Service worker registration failed:', error);
    });
  });
}
