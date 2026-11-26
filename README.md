# Reclify

Reclify builds Spotify playlists from catalog search, your top tracks, or your liked songs. Set release-year and duration bounds, control explicit tracks and tracks per artist, then review the list before saving it to Spotify.

## Screenshots

Chrome captures from the local demo with sample Spotify data.

![Reclify on desktop with a catalog seed, playlist filters, and a saved playlist preview](assets/reclify-builder-desktop.png)

<details>
<summary>Mobile screenshot</summary>

![Reclify on mobile with the liked songs source, playlist filters, and a saved playlist preview](assets/reclify-builder-mobile.png)

</details>

## Stack

[SolidJS](web/src/index.tsx) renders the browser UI. [Vite](vite.config.ts) builds the TypeScript frontend into `dist/`. [FastAPI](src/main.py) serves the built page and the same-origin API on a Cloudflare Python Worker. A SQLite-backed Durable Object stores each Spotify session and its previews. [Wrangler](wrangler.jsonc) configures the Worker, static assets, and session storage.

## Run locally

1. Install Node.js 22.12+ or 24+ and [uv](https://docs.astral.sh/uv/).
2. In the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard), select an app, enable Web API access, and register the exact redirect URL `http://127.0.0.1:8787/api/auth/callback`. Spotify Development Mode requires the app owner to have Premium and users to be on the app’s allowlist. New apps support up to five authorized users. [Spotify’s guide](https://developer.spotify.com/documentation/web-api/tutorials/february-2026-migration-guide)
3. Copy `.dev.vars.example` to `.dev.vars` and fill in `SPOTIFY_CLIENT_ID`. This PKCE flow uses the client ID.
4. Run:

   ```sh
   npm ci
   uv sync
   npm run dev
   ```

Open [http://127.0.0.1:8787](http://127.0.0.1:8787) and sign in with an invited account. Use the numeric loopback host to match Spotify’s callback. Rerun `npm run build` after frontend edits to refresh the assets Wrangler serves.

Playlist visibility defaults to unlisted. Anyone with a playlist link can open it.

Catalog keywords and genre feed Spotify's track search. Track and artist seeds add tracks by the selected artists, and album seeds add tracks from those releases. Release year, duration, explicit lyrics, and the artist cap apply across the selected source. Generation searches a bounded set of candidates, so tight filters can return fewer tracks than requested.

## Checks

```sh
npm run check
npm run build
uv run ruff check
uv run ruff format --check
uv run pytest
uv run pywrangler deploy --dry-run
```

## Deploy when ready

Set the Worker name in `wrangler.jsonc`, register `https://<your-worker-host>/api/auth/callback` in the Spotify dashboard, and set the two Worker variables below. Pick your intended Workers hostname or custom domain before setting the callback. Use your Worker configuration for the public client ID and redirect URI.

```json
"vars": {
  "SPOTIFY_CLIENT_ID": "<your-client-id>",
  "SPOTIFY_REDIRECT_URI": "https://<your-worker-host>/api/auth/callback"
}
```

Run `npx wrangler login` and `npm run deploy`. Wrangler provisions the session Durable Object from the migration in `wrangler.jsonc`. Deploying under a new hostname creates a new session boundary. Playlists already saved in Spotify stay in Spotify.
