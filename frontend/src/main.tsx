import { WebStorageStateStore } from 'oidc-client-ts';
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { AuthProvider } from 'react-oidc-context';
import { App } from './App';
import './styles.css';

// Written next to index.html by the CDK deployment.
interface Config {
  authority: string;
  clientId: string;
  loginDomain: string;
}

const site = `${window.location.origin}/`;
const config: Config = await fetch('/config.json').then((response) => response.json());
const logoutUrl = `${config.loginDomain}/logout?client_id=${config.clientId}&logout_uri=${encodeURIComponent(site)}`;

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <AuthProvider
      authority={config.authority}
      client_id={config.clientId}
      redirect_uri={site}
      scope="openid profile"
      userStore={new WebStorageStateStore({ store: window.localStorage })}
      // Removes the authorization code from the URL, as react-oidc-context requires.
      onSigninCallback={() => window.history.replaceState({}, document.title, window.location.pathname)}
    >
      <App logoutUrl={logoutUrl} />
    </AuthProvider>
  </StrictMode>,
);
