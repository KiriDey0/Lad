// SPDX-License-Identifier: AGPL-3.0-only
import { useEffect, useState } from "react";
import { Download, LoaderCircle, Trash2 } from "lucide-react";
import { bridge } from "../bridge";
import type { Track } from "../types";
import { IconButton } from "./ui";

type Status = "ready" | "queued" | "downloading" | "failed" | "missing";
interface DownloadState {
  downloadStatus: Status;
  downloadError?: string | null;
}

export function PlayerDownload({ track, enabled }: { track: Track; enabled: boolean }) {
  const id = track.id.split(":")[0];
  if (!window.lad || !/^\d+$/.test(id)) return null;
  return <DownloadControl key={id} id={id} enabled={enabled} />;
}

function DownloadControl({ id, enabled }: { id: string; enabled: boolean }) {
  const [item, setItem] = useState<DownloadState | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    let current = true;
    const refresh = () => {
      void bridge.rpc<DownloadState | null>("downloadStatus", { id }).then(
        value => { if (current) setItem(value); },
        () => {},
      );
    };
    refresh();
    const unsubscribe = bridge.onEvent(({ event }) => {
      if (event === "downloadsChanged") refresh();
    });
    return () => { current = false; unsubscribe(); };
  }, [id]);

  const status = item?.downloadStatus;
  const ready = status === "ready";
  const busy = pending || status === "queued" || status === "downloading";
  const label = ready ? "Удалить скачанный трек" : busy ? "Скачивается" : "Скачать трек";
  if (!enabled && !ready) return null;
  return <IconButton
    className={busy ? "shrink-0 animate-spin" : "shrink-0"}
    icon={busy ? LoaderCircle : ready ? Trash2 : Download}
    label={label}
    disabled={busy}
    title={error || item?.downloadError || label}
    active={ready}
    onClick={async () => {
      setPending(true);
      setError("");
      try {
        const method = ready ? "downloadRemove" : status === "failed" ? "downloadRetry" : "downloadStart";
        await bridge.rpc(method, { id });
        setItem(await bridge.rpc<DownloadState | null>("downloadStatus", { id }));
      } catch (err) {
        setError(err instanceof Error ? err.message : ready ? "Не удалось удалить трек" : "Не удалось скачать трек");
      } finally {
        setPending(false);
      }
    }}
  />;
}
