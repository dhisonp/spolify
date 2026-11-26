import { Show, createResource, createSignal } from "solid-js";
import { render } from "solid-js/web";
import { api, errorMessage, post, type Profile } from "./api";
import { Builder } from "./Builder";
import "./styles.css";

const authErrors: Record<string, string> = {
  oauth_denied: "Spotify sign-in was declined.",
  oauth_state: "Your sign-in expired. Start again to connect Spotify.",
  sign_in_required: "Your sign-in expired. Start again to connect Spotify.",
  spotify_forbidden: "Spotify denied access. Ask the Reclify app owner to check your invite.",
  spotify_rate_limit: "Spotify is rate limiting requests. Try signing in again shortly.",
  invalid_grant: "Your Spotify sign-in expired. Try again.",
};

function App() {
  const [profile, { mutate, refetch }] = createResource(async () => {
    try {
      return { user: await api<Profile | null>("/session") };
    } catch (error) {
      return { user: null, error: errorMessage(error) };
    }
  });
  const auth = new URLSearchParams(location.search).get("auth");
  const [error, setError] = createSignal(auth ? Object.hasOwn(authErrors, auth) ? authErrors[auth] : "Spotify sign-in failed. Try again." : "");
  const [signingOut, setSigningOut] = createSignal(false);
  if (auth) history.replaceState(null, "", "/");

  async function signOut() {
    setSigningOut(true);
    setError("");
    try {
      await post<void>("/auth/logout");
      mutate({ user: null });
    } catch (error) {
      setError(errorMessage(error));
    } finally {
      setSigningOut(false);
    }
  }

  return (
    <>
      <header class="header">
        <div class="container header-content">
          <a class="brand" href="/">Reclify<span>.</span></a>
          <Show when={profile()?.user} keyed>{(user) => (
            <div class="account">
              <span>{user.display_name || "Spotify connected"}</span>
              <button class="signout" type="button" onClick={signOut} disabled={signingOut()}>{signingOut() ? "Signing out…" : "Sign out"}</button>
            </div>
          )}</Show>
        </div>
      </header>
      <main>
        <div class="hero">
          <div class="container">
            <h1>Playlist power<br />in your hands<span>.</span></h1>
            <p>Pick your source, set the rules, and save the tracks you want to Spotify.</p>
          </div>
        </div>
        <div class="container content">
          <Show when={error()}><p role="alert" class="error">{error()}</p></Show>
          <Show when={!profile.loading} fallback={<p role="status">Checking your Spotify session…</p>}>
            <Show when={profile()?.user} fallback={
              <section class="panel connect">
                <h2>Connect Spotify</h2>
                <Show when={profile()?.error}>
                  <p class="error" role="alert">{profile()?.error}</p>
                  <button class="outline" type="button" onClick={() => refetch()}>Retry session check</button>
                </Show>
                <p>Sign in with an invited account to build and save a playlist.</p>
                <a class="primary" href="/api/auth/login">Sign in with Spotify <span aria-hidden="true">→</span></a>
              </section>
            }>
              <Builder />
            </Show>
          </Show>
        </div>
      </main>
    </>
  );
}

const root = document.getElementById("app");
if (!root) throw new Error("Missing Reclify app root");
render(() => <App />, root);
