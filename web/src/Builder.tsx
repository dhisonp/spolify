import { For, Show, createSignal, type JSX } from "solid-js";
import { ApiError, errorMessage, post, trackDuration, type Preview, type Seed, type Track } from "./api";
import { SeedPicker } from "./SeedPicker";

type Source = "catalog" | "top" | "liked";
type Window = "short_term" | "medium_term" | "long_term";
type Result = { id: string };
type DraftPreview = Preview & { title: string; public: boolean };

const sources: { value: Source; label: string }[] = [
  { value: "catalog", label: "Spotify catalog" },
  { value: "top", label: "Top tracks" },
  { value: "liked", label: "Liked songs" },
];

function optionalNumber(data: FormData, name: string) {
  const value = data.get(name);
  return typeof value === "string" && value !== "" ? Number(value) : undefined;
}

export function Builder() {
  const [source, setSource] = createSignal<Source>("catalog");
  const [window, setWindow] = createSignal<Window>("medium_term");
  const [seeds, setSeeds] = createSignal<Seed[]>([]);
  const [keywords, setKeywords] = createSignal("");
  const [genre, setGenre] = createSignal("");
  const [preview, setPreview] = createSignal<DraftPreview>();
  const [tracks, setTracks] = createSignal<Track[]>([]);
  const [requested, setRequested] = createSignal(20);
  const [working, setWorking] = createSignal<"preview" | "save">();
  const [draftLocked, setDraftLocked] = createSignal(false);
  const [saved, setSaved] = createSignal<Result>();
  const [formError, setFormError] = createSignal("");
  const [saveError, setSaveError] = createSignal("");
  const [reconnect, setReconnect] = createSignal(false);
  let resultsHeading: HTMLHeadingElement | undefined;

  function capture(error: unknown, display: (message: string) => void) {
    display(errorMessage(error));
    setReconnect(error instanceof ApiError &&
      ["sign_in_required", "spotify_unauthorized", "invalid_grant"].includes(error.code));
  }

  const generate: JSX.EventHandler<HTMLFormElement, SubmitEvent> = async (event) => {
    event.preventDefault();
    if (working()) return;
    const data = new FormData(event.currentTarget);
    const count = Number(data.get("count"));
    const kind = source();
    const selectedSource = kind === "catalog"
      ? { kind, keywords: keywords(), genre: genre(), seeds: seeds().map(({ kind, id }) => ({ kind, id })) }
      : kind === "top" ? { kind, window: window() } : { kind };
    const title = String(data.get("title")).trim();
    const isPublic = data.get("visibility") === "public";
    setWorking("preview");
    setFormError("");
    setReconnect(false);
    try {
      const result = await post<Preview>("/playlists/preview", {
        source: selectedSource,
        title,
        description: data.get("description"),
        public: isPublic,
        count,
        allow_explicit: data.has("allow_explicit"),
        year_min: optionalNumber(data, "year_min"),
        year_max: optionalNumber(data, "year_max"),
        duration_min: optionalNumber(data, "duration_min"),
        duration_max: optionalNumber(data, "duration_max"),
        artist_cap: optionalNumber(data, "artist_cap"),
      });
      setRequested(count);
      setSaved(undefined);
      setSaveError("");
      setDraftLocked(false);
      setTracks(result.tracks);
      setPreview({ ...result, title, public: isPublic });
      resultsHeading?.focus();
    } catch (error) {
      if (!draftLocked()) {
        setPreview(undefined);
        setTracks([]);
        setSaved(undefined);
        setSaveError("");
      }
      capture(error, setFormError);
    } finally {
      setWorking(undefined);
    }
  };

  async function save() {
    const draft = preview()?.draft_id;
    if (!draft || !tracks().length || working() || saved()) return;
    setWorking("save");
    setSaveError("");
    setReconnect(false);
    try {
      setSaved(await post<Result>("/playlists/save", { draft_id: draft, track_ids: tracks().map((track) => track.id) }));
    } catch (error) {
      setDraftLocked(true);
      capture(error, setSaveError);
    } finally {
      setWorking(undefined);
    }
  }

  return (
    <>
      <div class="provider"><img src="/spotify-logo.png" alt="Spotify" width="85" /></div>
      <div class="workspace">
      <form class="panel builder" onSubmit={generate}>
        <h2>Build a playlist</h2>
        <fieldset>
          <legend>Track source</legend>
          <div class="sources">
            <For each={sources}>{(item) => (
              <label>
                <input type="radio" name="source" value={item.value}
                  checked={source() === item.value} onChange={() => setSource(item.value)} />
                <span>{item.label}</span>
              </label>
            )}</For>
          </div>
          <Show when={source() === "catalog"}>
            <div class="field-grid">
              <label>Keywords<input name="keywords" maxlength={100} value={keywords()}
                onInput={(event) => setKeywords(event.currentTarget.value)} placeholder="e.g. live session" /></label>
              <label>Genre<input name="genre" maxlength={100} value={genre()}
                onInput={(event) => setGenre(event.currentTarget.value)} placeholder="e.g. indie rock" /></label>
            </div>
            <SeedPicker seeds={seeds()} setSeeds={setSeeds} />
          </Show>
          <Show when={source() === "top"}>
            <label>Listening window
              <select name="window" value={window()} onChange={(event) => {
                const value = event.currentTarget.value;
                if (value === "short_term" || value === "medium_term" || value === "long_term") setWindow(value);
              }}>
                <option value="short_term">Last month</option>
                <option value="medium_term">Last six months</option>
                <option value="long_term">Last year</option>
              </select>
            </label>
          </Show>
        </fieldset>
        <fieldset>
          <legend>Track filters</legend>
          <div class="field-grid">
            <Range label="Release year" minName="year_min" maxName="year_max" min={1900} max={2100} />
            <Range label="Duration in seconds" minName="duration_min" maxName="duration_max" min={0} max={86400} />
            <label>Max tracks per artist
              <input type="number" name="artist_cap" min={1} max={50} placeholder="Any" />
            </label>
            <label>Track count<input type="number" name="count" min={1} max={50} value={20} required /></label>
          </div>
          <label class="check"><input type="checkbox" name="allow_explicit" checked /> Allow explicit tracks</label>
        </fieldset>
        <fieldset>
          <legend>Playlist details</legend>
          <div class="field-grid">
            <label>Title<input name="title" required maxlength={100} placeholder="Name your playlist" /></label>
            <label>Visibility<select name="visibility"><option value="unlisted">Unlisted (anyone with the link)</option><option value="public">Public</option></select></label>
          </div>
          <label>Description<textarea name="description" rows={2} maxlength={300} placeholder="Optional" /></label>
        </fieldset>
        <Show when={formError()}><p class="error" role="alert">{formError()}</p></Show>
        <button class="primary" type="submit" disabled={!!working()}>{working() === "preview" ? "Finding tracks…" : "Preview playlist"} <span aria-hidden="true">→</span></button>
      </form>
      <section class="panel preview" aria-labelledby="preview-title">
        <div class="label-row">
          <h2 id="preview-title" ref={resultsHeading} tabindex={-1}>Preview</h2>
          <Show when={preview()}><span class="mono" aria-live="polite">{tracks().length} {tracks().length === 1 ? "track" : "tracks"}</span></Show>
        </div>
        <Show when={!preview()}><p class="muted">Your track list will appear here.</p></Show>
        <Show when={preview()} keyed>{(result) => (
          <>
            <p class="draft-details"><strong>{result.title}</strong><small>{result.public ? "Public" : "Unlisted · anyone with the link"}</small></p>
            <Show when={result.tracks.length < requested()}>
              <p class="notice">{result.tracks.length === 0
                ? "No tracks matched. Try changing the source or filters."
                : `Found ${result.tracks.length} of ${requested()} requested tracks within your filters.`}</p>
            </Show>
            <Show when={tracks().length}>
              <ol class="tracklist">
                <For each={tracks()}>{(track, index) => (
                  <li>
                    <span class="track-number mono">{index() + 1}</span>
                    <div class="track-name">
                      <a href={`https://open.spotify.com/track/${track.id}`} target="_blank" rel="noreferrer">{track.name}</a>
                      <small>{track.artist}{track.year ? ` · ${track.year}` : ""}{track.explicit ? " · Explicit" : ""}</small>
                    </div>
                    <span class="mono track-duration">{trackDuration(track.duration_ms)}</span>
                    <Show when={!saved() && !draftLocked()}>
                      <button type="button" class="remove" aria-label={`Remove ${track.name}`} disabled={!!working()}
                        onClick={() => setTracks(tracks().filter((item) => item.id !== track.id))}>×</button>
                    </Show>
                  </li>
                )}</For>
              </ol>
            </Show>
            <Show when={result.tracks.length > 0 && !tracks().length}><p class="muted">All tracks were removed. Generate a new preview to start again.</p></Show>
            <Show when={saveError()}><p class="error" role="alert">{saveError()}</p></Show>
            <Show when={saved()} keyed fallback={
              <button type="button" class="primary" onClick={save} disabled={!tracks().length || !!working()}>
                {working() === "save" ? "Saving…" : draftLocked() ? "Retry save" : "Save to Spotify"}
              </button>
            }>{(playlist) => (
              <a class="primary" href={`https://open.spotify.com/playlist/${playlist.id}`} target="_blank" rel="noreferrer">Open saved playlist <span aria-hidden="true">↗</span></a>
            )}</Show>
          </>
        )}</Show>
        <Show when={reconnect()}><a class="outline" href="/api/auth/login">Reconnect Spotify</a></Show>
      </section>
      </div>
    </>
  );
}

function Range(props: { label: string; minName: string; maxName: string; min: number; max: number }) {
  return (
    <div>
      <div class="field-label">{props.label}</div>
      <div class="range">
        <input aria-label={`Minimum ${props.label.toLowerCase()}`} type="number" name={props.minName} min={props.min} max={props.max} placeholder="Min" />
        <span aria-hidden="true">–</span>
        <input aria-label={`Maximum ${props.label.toLowerCase()}`} type="number" name={props.maxName} min={props.min} max={props.max} placeholder="Max" />
      </div>
    </div>
  );
}
