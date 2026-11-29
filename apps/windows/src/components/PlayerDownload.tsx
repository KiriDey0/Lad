// SPDX-License-Identifier: AGPL-3.0-only
import { useEffect, useState } from "react";
import { Check, Download, LoaderCircle } from "lucide-react";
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
  const label = ready ? "Скачано" : busy ? "Скачивается"
    : error || item?.downloadError || "Скачать трек";
  if (!enabled && !ready) return null;
  return <IconButton
    className={busy ? "shrink-0 animate-spin" : "shrink-0"}
    icon={ready ? Check : busy ? LoaderCircle : Download}
    label={label}
    disabled={busy}
    aria-disabled={ready || undefined}
    active={ready}
    onClick={async () => {
      if (ready) return;
      setPending(true);
      setError("");
      try {
        await bridge.rpc<DownloadState>(status === "failed" ? "downloadRetry" : "downloadStart", { id });
        setItem(await bridge.rpc<DownloadState | null>("downloadStatus", { id }));
      } catch (err) {
        setError(err instanceof Error ? err.message : "Не удалось скачать трек");
      } finally {
        setPending(false);
      }
    }}
  />;
}
