import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import './tokens.css';
import './app.css';
import { App } from './App';
import { adoptTokenFromHash } from './pairing';

// Phone pairing (plan Task 5): a QR-opened URL carries #token=… — adopt it
// into storage and scrub it from the address bar before first render.
adoptTokenFromHash();

const rootEl = document.getElementById('root');
if (!rootEl) {
  throw new Error('root element missing from index.html');
}

createRoot(rootEl).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
