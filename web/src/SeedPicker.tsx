import { For, Show, createSignal } from "solid-js";
import { api, errorMessage, post, seedFromLink, type Kind, type Seed } from "./api";

export function SeedPicker(props: { seeds: Seed[]; setSeeds: (seeds: Seed[]) => void }) {
  const [kind, setKind] = createSignal<Kind>("track");
  const [input, setInput] = createSignal("");
  const [results, setResults] = createSignal<Seed[]>();
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal("");

  const spotifyUrl = (seed: Seed) => `https://open.spotify.com/${seed.kind}/${seed.id}`;
  const hasSeed = (seed: Seed) => props.seeds.some((item) => item.id === seed.id && item.kind === seed.kind);

  function add(seed: Seed) {
    if (props.seeds.length >= 5 || hasSeed(seed)) return;
    props.setSeeds([...props.seeds, seed]);
    setInput("");
    setResults(undefined);
  }

  async function lookup() {
    const query = input().trim();
    if (!query || busy() || props.seeds.length >= 5) return;
    setBusy(true);
    setError("");
    setResults(undefined);
    try {
      if (query.startsWith("spotify:") || /^https?:\/\//i.test(query)) {
        const seed = seedFromLink(query);
        if (!seed) throw new Error("Paste a Spotify track, artist, or album link or URI.");
        const result = await post<Seed>("/catalog/resolve", seed);
        if (hasSeed(result)) throw new Error("This seed is already selected.");
        add(result);
      } else {
        const params = new URLSearchParams({ q: query, kind: kind() });
        setResults(await api<Seed[]>(`/catalog?${params}`));
      }
    } catch (error) {
      setError(errorMessage(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div class="seed-picker">
      <div class="label-row">
        <label for="seed-query">Spotify seeds</label>
        <span class="mono">{props.seeds.length}/5</span>
      </div>
      <div class="seed-search">
        <select aria-label="Seed type" value={kind()} onChange={(event) => {
          const value = event.currentTarget.value;
          if (value === "track" || value === "artist" || value === "album") setKind(value);
          setResults(undefined);
        }} disabled={busy() || props.seeds.length >= 5}>
          <option value="track">Track</option>
          <option value="artist">Artist</option>
          <option value="album">Album</option>
        </select>
        <input id="seed-query" value={input()} maxlength={250} placeholder="Search or paste a Spotify link"
          onInput={(event) => { setInput(event.currentTarget.value); setResults(undefined); setError(""); }}
          onKeyDown={(event) => { if (event.key === "Enter") { event.preventDefault(); void lookup(); } }}
          disabled={busy() || props.seeds.length >= 5} />
        <button type="button" class="outline" disabled={!input().trim() || busy() || props.seeds.length >= 5} onClick={lookup}>
          {busy() ? "Searching…" : "Find seed"}
        </button>
      </div>
      <Show when={error()}><p class="error" role="alert">{error()}</p></Show>
      <Show when={results()} keyed>{(items) => (
        <ul class="seed-results" aria-label="Seed search results">
          <For each={items} fallback={<li>No matches found.</li>}>{(seed) => (
            <li>
              <div>
                <a href={spotifyUrl(seed)} target="_blank" rel="noreferrer"><strong>{seed.name}</strong></a>
                <small>{seed.detail}</small>
              </div>
              <button type="button" aria-label={`Add ${seed.name}`} onClick={() => add(seed)} disabled={hasSeed(seed)}>
                {hasSeed(seed) ? "Added" : "Add +"}
              </button>
            </li>
          )}</For>
        </ul>
      )}</Show>
      <Show when={props.seeds.length}>
        <ul class="seeds" aria-label="Selected seeds">
          <For each={props.seeds}>{(seed) => (
            <li>
              <a href={spotifyUrl(seed)} target="_blank" rel="noreferrer">{seed.name}</a>
              <button type="button" aria-label={`Remove seed ${seed.name}`}
                onClick={() => props.setSeeds(props.seeds.filter((item) => item !== seed))}>×</button>
            </li>
          )}</For>
        </ul>
      </Show>
    </div>
  );
}
