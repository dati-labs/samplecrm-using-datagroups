import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { hasAuthParams, useAuth } from 'react-oidc-context';

interface Contact {
  id: number;
  name: string;
  email: string;
  phone: string;
  company: string;
}
type Draft = Omit<Contact, 'id'>;

const EMPTY: Draft = { name: '', email: '', phone: '', company: '' };
const FIELDS: [keyof Draft, string][] = [
  ['name', 'Nome'],
  ['email', 'E-mail'],
  ['phone', 'Telefone'],
  ['company', 'Empresa'],
];
const REFRESH_MS = 2000;

export function App({ logoutUrl }: { logoutUrl: string }) {
  const auth = useAuth();
  const triedSignin = useRef(false);
  const [redirectError, setRedirectError] = useState('');

  // The login screen is the Cognito managed login, so an anonymous visitor goes straight to it.
  useEffect(() => {
    if (!hasAuthParams() && !auth.isAuthenticated && !auth.activeNavigator && !auth.isLoading && !triedSignin.current) {
      triedSignin.current = true;
      auth.signinRedirect().catch((error: Error) => setRedirectError(error.message));
    }
  }, [auth]);

  const error = auth.error?.message ?? redirectError;
  if (error) return <p className="message">Falha na autenticação: {error}</p>;
  if (!auth.isAuthenticated || !auth.user) return <p className="message">Carregando…</p>;
  const profile = auth.user.profile;
  return (
    <Contacts
      token={auth.user.id_token ?? ''}
      tenant={String(profile['custom:tenant_id'] ?? '')}
      username={String(profile['cognito:username'] ?? '')}
      onLogout={() => void auth.removeUser().then(() => window.location.assign(logoutUrl))}
    />
  );
}

interface ContactsProps {
  token: string;
  tenant: string;
  username: string;
  onLogout: () => void;
}

function Contacts({ token, tenant, username, onLogout }: ContactsProps) {
  const [contacts, setContacts] = useState<Contact[]>([]);
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null);
  const [unavailable, setUnavailable] = useState(false);
  const [draft, setDraft] = useState<Draft>(EMPTY);
  const [editing, setEditing] = useState<number | null>(null);
  const [error, setError] = useState('');

  const request = useCallback(
    async (method: string, path = '', body?: Draft) => {
      const response = await fetch(`/api/contacts${path}`, {
        method,
        headers: { Authorization: `Bearer ${token}`, ...(body && { 'Content-Type': 'application/json' }) },
        body: body && JSON.stringify(body),
      });
      const data = response.status === 204 ? null : await response.json().catch(() => null);
      if (!response.ok) throw new Error(data?.message ?? `Erro ${response.status}.`);
      return data;
    },
    [token],
  );

  const refresh = useCallback(async () => {
    try {
      setContacts(await request('GET'));
      setUpdatedAt(new Date());
      setUnavailable(false);
    } catch {
      setUnavailable(true);
    }
  }, [request]);

  // The next refresh starts 2 seconds after the previous one ends, so slow answers never pile up.
  useEffect(() => {
    let active = true;
    let timer = 0;
    const loop = async () => {
      await refresh();
      if (active) timer = window.setTimeout(loop, REFRESH_MS);
    };
    void loop();
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [refresh]);

  const run = async (work: () => Promise<unknown>) => {
    setError('');
    try {
      await work();
      await refresh();
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    void run(async () => {
      await request(editing === null ? 'POST' : 'PUT', editing === null ? '' : `/${editing}`, draft);
      setDraft(EMPTY);
      setEditing(null);
    });
  };

  const edit = (contact: Contact) => {
    setEditing(contact.id);
    setDraft({ name: contact.name, email: contact.email, phone: contact.phone, company: contact.company });
  };

  const remove = (contact: Contact) => {
    if (window.confirm(`Excluir o contato ${contact.name}?`)) void run(() => request('DELETE', `/${contact.id}`));
  };

  return (
    <main>
      <header>
        <h1>
          SampleCRM <span className="tenant">{tenant}</span>
        </h1>
        <div>
          <span className="user">{username}</span>
          <button type="button" onClick={onLogout}>
            Sair
          </button>
        </div>
      </header>
      {unavailable && (
        <p className="notice" role="alert">
          Banco de dados indisponível. A lista volta a ser atualizada quando o banco responder.
        </p>
      )}
      <form onSubmit={submit}>
        {FIELDS.map(([field, label]) => (
          <label key={field}>
            {label}
            <input
              type={field === 'email' ? 'email' : 'text'}
              value={draft[field]}
              maxLength={200}
              required={field === 'name'}
              onChange={(event) => setDraft({ ...draft, [field]: event.target.value })}
            />
          </label>
        ))}
        <button type="submit">{editing === null ? 'Adicionar' : 'Salvar'}</button>
        {editing !== null && (
          <button type="button" onClick={() => (setEditing(null), setDraft(EMPTY))}>
            Cancelar
          </button>
        )}
      </form>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <table>
        <caption>
          {contacts.length} contatos
          {updatedAt && ` · atualizado às ${updatedAt.toLocaleTimeString('pt-BR')}`}
        </caption>
        <thead>
          <tr>
            <th>Nome</th>
            <th>E-mail</th>
            <th>Telefone</th>
            <th>Empresa</th>
            <th>
              <span className="hidden">Ações</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {contacts.map((contact) => (
            <tr key={contact.id}>
              <td>{contact.name}</td>
              <td>{contact.email}</td>
              <td>{contact.phone}</td>
              <td>{contact.company}</td>
              <td className="actions">
                <button type="button" onClick={() => edit(contact)}>
                  Editar
                </button>
                <button type="button" onClick={() => remove(contact)}>
                  Excluir
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </main>
  );
}
