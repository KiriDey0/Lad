// SPDX-License-Identifier: AGPL-3.0-only
import { Segmented } from "@kiridey/orbit-ui";
import { useCallback, useEffect, useState } from "react";
import { ArrowLeft, Download, Play, Shuffle, Trash2 } from "lucide-react";
import { bridge } from "../bridge";
import type { Card, Track } from "../types";
import { Art, Button, IconButton } from "./ui";

type Quality = "low" | "high";
type Kind = "tracks" | "albums" | "playlists";
type DownloadCard = Card & { downloadedCount: number; total: number };
type DownloadTrack = Track & { downloaded?: boolean; bytes?: number };
type Listing = { cards: DownloadCard[]; tracks: DownloadTrack[]; total: number };
type Detail = DownloadCard & { tracks: DownloadTrack[] };
const number = new Intl.NumberFormat("ru", { maximumFractionDigits: 1 });

function space(bytes: number) {
  if (bytes >= 2 ** 30) return number.format(bytes / 2 ** 30) + " ГБ";
  if (bytes >= 2 ** 20) return number.format(bytes / 2 ** 20) + " МБ";
  if (bytes >= 1024) return number.format(bytes / 1024) + " КБ";
  return number.format(bytes) + " Б";
}

export function DownloadSettings({ onOpen }: { onOpen: () => void }) {
  const [bytes, setBytes] = useState<number | null>(null);
  const [quality, setQuality] = useState<Quality>("high");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    if (!window.lad) return;
    let alive = true;
    const refresh = () => void bridge.rpc<{ bytes: number }>("downloadSummary").then(
      summary => { if (alive) setBytes(summary.bytes); },
      () => { if (alive) setError("Не удалось прочитать размер загрузок"); },
    );
    refresh();
    void bridge.rpc<{ audioQuality?: Quality }>("snapshot").then(
      snapshot => { if (alive && snapshot.audioQuality) setQuality(snapshot.audioQuality); },
      () => {},
    );
    const stop = bridge.onEvent(({ event }) => { if (event === "downloadsChanged") refresh(); });
    return () => { alive = false; stop(); };
  }, []);
  if (!window.lad) return null;
  return <section className="settings-section">
    <h2>Загрузки</h2>
    <div className="setting-row">
      <div><strong>Скачанное на этом устройстве</strong><p>{bytes === null ? "Считаю размер…" : "Занято " + space(bytes)}</p></div>
      <Button icon={Download} variant="secondary" onClick={onOpen}>Открыть скачанное</Button>
    </div>
    <div className="setting-row">
      <div><strong>Качество звука</strong><p>Для воспроизведения и новых загрузок</p></div>
      <Segmented
        label="Качество звука"
        options={[
          { value: "low", label: "Низкое" },
          { value: "high", label: "Высокое" },
        ]}
        value={quality}
        disabled={saving}
        onValueChange={async value => {
          const selected = value as Quality;
          if (selected === quality) return;
          setSaving(true);
          setError("");
          try {
            await bridge.rpc("setAudioQuality", { quality: selected });
            setQuality(selected);
          } catch (err) {
            setError(err instanceof Error ? err.message : "Не удалось сохранить качество");
          } finally {
            setSaving(false);
          }
        }}
      />
    </div>
    {error && <p role="alert">{error}</p>}
  </section>;
}

const tabs = { tracks: "Все треки", albums: "Альбомы", playlists: "Плейлисты" } as const;
const keyOf = (card: DownloadCard) => ({kind: card.type, id: card.id, owner: card.owner});

export function DownloadsPage() {
  const [kind, setKind] = useState<Kind>("tracks");
  const [selection, setSelection] = useState<DownloadCard | null>(null);
  const [list, setList] = useState<Listing | null>(null);
  const [detail, setDetail] = useState<Detail | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const refresh = useCallback(async () => {
    if (selection) {
      const value = await bridge.rpc<Detail | null>("downloadDetail", keyOf(selection));
      setDetail(value);
      if (!value) setSelection(null);
    } else {
      const page = await bridge.rpc<Listing>("downloadBrowse", {kind, limit:200});
      while (page.cards.length + page.tracks.length < page.total) {
        const offset = page.cards.length + page.tracks.length;
        const next = await bridge.rpc<Listing>("downloadBrowse", {kind, offset, limit:200});
        if (!next.cards.length && !next.tracks.length) break;
        page.cards.push(...next.cards);
        page.tracks.push(...next.tracks);
      }
      setList(page);
    }
  }, [kind, selection]);
  const showError = (error: unknown) => setError(error instanceof Error ? error.message : "Действие не удалось");
  useEffect(() => {
    const update = () => void refresh().catch(err => setError(err instanceof Error ? err.message : "Не удалось прочитать скачанное"));
    update();
    return bridge.onEvent(({ event }) => { if (event === "downloadsChanged") update(); });
  }, [refresh]);

  async function command(method: string, params: Record<string, unknown>) {
    setBusy(true);
    setError("");
    try {
      await bridge.rpc(method, params);
      await refresh();
    } catch (err) {
      showError(err);
    } finally {
      setBusy(false);
    }
  }
  const tracks = selection ? detail?.tracks.filter(track => track.downloaded) ?? [] : list?.tracks ?? [];
  const playback = selection ? keyOf(selection) : { kind: "tracks" };
  const canPlay = selection || kind === "tracks";
  return <div className="settings-page">
    <div className="page-heading">
      {selection && <Button icon={ArrowLeft} variant="ghost" onClick={() => { setSelection(null); setDetail(null); }}>Скачанное</Button>}
      <h1>{selection ? selection.title : "Скачанное"}</h1>
    </div>
    {!selection && <div className="section-title" aria-label="Разделы скачанного">
      {(Object.keys(tabs) as Kind[]).map(tab => <Button key={tab} variant={kind === tab ? "tonal" : "ghost"}
        aria-pressed={kind === tab} onClick={() => { if (kind !== tab) { setList(null); setKind(tab); } }}>{tabs[tab]}</Button>)}
    </div>}
    {error && <p role="alert">{error}</p>}
    {selection && detail && <p>{detail.downloadedCount} из {detail.total} треков скачано</p>}
    {Boolean(canPlay && tracks.length) && <div className="section-title">
      <Button icon={Play} disabled={busy} onClick={() => void command("downloadPlay", playback)}>Играть</Button>
      <Button icon={Shuffle} variant="secondary" disabled={busy} onClick={() => void command("downloadPlay", {...playback, shuffle: true})}>Перемешать</Button>
      {selection && <IconButton icon={Trash2} label="Удалить загрузку" disabled={busy}
        onClick={() => void command("downloadRemove", keyOf(selection))} />}
    </div>}
    <section className="settings-section">
      {!selection && list?.cards.map(card => <div className="setting-row" key={card.type + ":" + card.owner + ":" + card.id}>
        <div><strong>{card.title}</strong><p>{card.downloadedCount} из {card.total} треков скачано</p></div>
        <Button variant="secondary" onClick={() => {setDetail(null); setSelection(card);}}>Открыть</Button>
      </div>)}
      {tracks.map((track, index) => <div className="setting-row" key={track.id + ":" + index}>
        <div className="flex min-w-0 items-center gap-3">
          <Art item={track} size="sm" />
          <div><strong>{track.title}</strong><p>{track.artist}</p></div>
        </div>
        <div className="flex shrink-0">
          <IconButton icon={Play} label={"Включить " + track.title} disabled={busy}
            onClick={() => void command("downloadPlay", {...playback, index})} />
          {!selection && <IconButton icon={Trash2} label={"Удалить загрузку " + track.title} disabled={busy}
            onClick={() => void command("downloadRemove", {kind: "track", id: track.id})} />}
        </div>
      </div>)}
      {!selection && list?.total === 0 && <p>Здесь пока ничего нет</p>}
    </section>
  </div>;
}
