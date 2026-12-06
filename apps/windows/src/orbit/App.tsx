import { InterfaceDesignSetting } from "../InterfaceDesignSetting";
import { OrbitToggle as OrbitSwitch } from "./components/OrbitToggle";
import {
  OrbitProvider,
  Container,
  SideNav,
  TabBar,
  SearchField,
  SelectField,
  TextField,
  FilterChips,
  Segmented,
  Toast,
  ToastViewport,
  Button as OrbitButton,
} from "@kiridey/orbit-ui";
import { AccentColorPicker } from "./components/AccentColorPicker";
import {
  ArtistPage,
  NewReleases,
  DislikesPage,
} from "./components/CatalogDiscovery";
import {
  PageMemoryContext,
  usePageNavigation,
  usePageState,
} from "./pageNavigation";
import { HorizontalGallery } from "./components/HorizontalGallery";
import { MobileDock } from "./components/MobileDock";
import { QueuePanel } from "./components/QueuePanel";
import { Modal } from "./components/Modal";
import {
  deviceTitle,
  deviceLabel,
  deviceContext,
  deviceAmbiguous,
} from "../../../../shared/devices/identity.mjs";
import { WaveBackdrop } from "./wave/WaveBackdrop";
// SPDX-License-Identifier: AGPL-3.0-only
import {
  useState,
  useEffect,
  useCallback,
  useRef,
  type ReactNode,
  type CSSProperties,
} from "react";
import {
  AudioLines,
  Search,
  Heart,
  HeartOff,
  Library,
  Settings,
  ChevronRight,
  ChevronLeft,
  Play,
  Pause,
  SkipBack,
  SkipForward,
  Shuffle,
  Repeat,
  Repeat1,
  Volume2,
  VolumeX,
  ListMusic,
  FileText,
  Monitor,
  Speaker,
  Plus,
  ArrowUpRight,
  LogOut,
  X,
  GripVertical,
  Trash2,
  ArrowUp,
  ArrowDown,
  Link,
  Check,
  Radio,
  RefreshCw,
  Wifi,
  ExternalLink,
  Copy,
  Keyboard,
  SlidersHorizontal,
  ArrowRight,
  LoaderCircle,
  Disc3,
  Music2,
  Headphones,
  Info,
  Pin,
  AlertCircle,
} from "lucide-react";
import clsx from "clsx";
import { CollectionBrowser } from "./components/CollectionBrowser";
import { UpdateSection } from "./components/UpdateSection";
import { bridge } from "./bridge";
import { Download as DownloadIcon } from "lucide-react";
import { DownloadSettings, DownloadsPage } from "./components/Downloads";
import { PlayerDownload } from "./components/PlayerDownload";
import { useGlassPointer } from "../useGlassPointer";
import {
  initialState,
  type State,
  type Track,
  type Card,
  type Lyrics,
  type SearchResult,
  type Collection,
} from "./types";
import {
  Button,
  IconButton,
  LikeButton,
  Art,
  Empty,
  Skeleton,
  duration,
} from "./components/ui";
import { AudioEngine } from "./components/AudioEngine";
import {
  AudioSettingsPage,
  EqualizerPage,
} from "./components/AudioSettingsPages";
import { ExplicitBadge } from "./components/ExplicitBadge";
import {
  TrackActionsProvider,
  TrackMetadata,
  TrackAlbumLink,
  ArtistLinks,
  useTrackActions,
} from "./components/TrackActions";
import {
  CollectionActionsProvider,
  CollectionControls,
  useCollectionActions,
} from "./components/CollectionActions";
import { usePinnedCollections, collectionKey } from "./usePinnedCollections";
import { TrackProgress } from "./components/TrackProgress";
import {
  loadTheme,
  applyTheme,
  defaultTheme,
  orbitTokens,
  type Theme,
} from "./theme";
import {
  interfaceScaleOptions,
  stepInterfaceScale,
  MIN_INTERFACE_SCALE,
  MAX_INTERFACE_SCALE,
} from "./interfaceScale";
import { loadAudioSettings, saveAudioSettings } from "./audioSettings";
import type { AudioSettings } from "./types";

type Page =
  | "home"
  | "search"
  | "collection"
  | "liked"
  | "dislikes"
  | "releases"
  | "now"
  | "settings"
  | "downloads"
  | "audio"
  | "equalizer"
  | "detail";
type Content = {
  cards: Card[];
  tracks: Track[];
  title?: string;
  total?: number;
  albums?: Card[];
  tracksTitle?: string;
  likesError?: string;
};
export default function App() {
  useGlassPointer();
  const [state, setState] = useState<State>(initialState);
  const scope = state.profile
    ? `${state.demo ? "demo" : "account"}:${state.profile.uid}`
    : "local-device";
  const navigation = usePageNavigation<{ page: Page; detail: Card | null }>(
    { page: "home", detail: null },
    scope,
  );
  const { page, detail } = navigation.route;
  const nav = useCallback(
    (target: Page) => {
      if (target !== page) navigation.navigate({ page: target, detail: null });
    },
    [page, navigation.navigate],
  );
  const [queueOpen, setQueueOpen] = useState(
    () => matchMedia("(min-width: 1200px)").matches,
  );
  useEffect(() => {
    const query = matchMedia("(min-width:1200px)");
    const resized = () => {
      if (!query.matches) setQueueOpen(false);
    };
    query.addEventListener("change", resized);
    return () => query.removeEventListener("change", resized);
  }, []);
  const [modal, setModal] = useState<
    "login" | "devices" | "link" | "wave" | null
  >(null);
  const [toast, setToast] = useState("");
  const [busy, setBusy] = useState(false);
  const [content, setContent] = usePageState<Content>(
    "content",
    { cards: [], tracks: [] },
    navigation.memory,
  );
  const [loading, setLoading] = usePageState(
    "loading",
    false,
    navigation.memory,
  );
  const [error, setError] = usePageState("error", "", navigation.memory);
  const [query, setQuery] = usePageState("query", "", navigation.memory);
  const [searchType, setSearchType] = usePageState(
    "searchType",
    "all",
    navigation.memory,
  );
  const [searchResult, setSearchResult] = usePageState<SearchResult | null>(
    "searchResult",
    null,
    navigation.memory,
  );
  const [searchPage, setSearchPage] = usePageState(
    "searchPage",
    0,
    navigation.memory,
  );
  const [artistView, setArtistView] = usePageState<
    "overview" | "tracks" | "albums"
  >("artistView", "overview", navigation.memory);
  const [library, setLibrary] = useState<{
    scope: string;
    playlists: Card[];
    albums: Card[];
  } | null>(null);
  const [ratings, setRatings] = useState<
    Record<string, { liked?: boolean; disliked?: boolean }>
  >({});
  const ratingBusy = useRef(new Set<string>());
  useEffect(() => {
    setRatings({});
    ratingBusy.current.clear();
  }, [scope]);
  const [refreshKey, setRefreshKey] = useState(0);
  const [theme, setTheme] = useState<Theme>(loadTheme);
  const [audioSettings, setAudioSettings] =
    useState<AudioSettings>(loadAudioSettings);
  const searchRef = useRef<HTMLInputElement>(null);
  const requestId = useRef(0);
  const stateRef = useRef(state);
  stateRef.current = state;
  const updateAudioSettings = useCallback((value: AudioSettings) => {
    setAudioSettings(value);
    saveAudioSettings(value);
  }, []);
  const notice = useCallback((message: string) => setToast(message), []);
  const pins = usePinnedCollections(
    scope,
    library?.scope === scope ? (library?.playlists ?? null) : null,
    notice,
  );
  const albumSaved = (card: Card) =>
    library?.scope === scope && !!library?.albums.some((a) => a.id === card.id);
  const act = useCallback(
    async <T,>(
      method: string,
      params: Record<string, unknown> = {},
    ): Promise<T | undefined> => {
      try {
        return await bridge.rpc<T>(method, params);
      } catch (e) {
        notice((e as Error).message);
        return undefined;
      }
    },
    [notice],
  );
  useEffect(() => {
    let active = true;
    let receivedState = false;
    let pendingPlayback: State["playback"] | undefined;
    const off = bridge.onEvent(({ event, data }) => {
      if (event === "state") {
        receivedState = true;
        setState(data);
      } else if (event === "playback") {
        if (receivedState) setState((previous) => ({ ...previous, playback: data }));
        else pendingPlayback = data;
      }
      if (event === "notice") notice(data.message);
    });
    void bridge
      .rpc<State>("snapshot")
      .then((snapshot) => {
        if (active && !receivedState) {
          receivedState = true;
          setState(pendingPlayback && pendingPlayback.positionAt >= snapshot.playback.positionAt
            ? { ...snapshot, playback: pendingPlayback }
            : snapshot);
        }
      })
      .catch(() => {});
    return () => {
      active = false;
      off();
    };
  }, [notice]);
  useEffect(() => {
    if (toast) {
      const t = setTimeout(() => setToast(""), 6500);
      return () => clearTimeout(t);
    }
  }, [toast]);
  useEffect(() => applyTheme(theme), [theme]);
  useEffect(() => {
    if (!state.profile) {
      setLibrary(null);
      return;
    }
    let cancelled = false;
    void bridge
      .rpc<{ playlists: Card[]; albums: Card[] }>("library")
      .then((x) => {
        if (!cancelled && scope) setLibrary({ ...x, scope });
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [state.profile?.uid, state.demo, refreshKey]);
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement;
      const typing =
        ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName) ||
        target.isContentEditable;
      if ((e.metaKey || e.ctrlKey) && e.key === "k") {
        e.preventDefault();
        nav("search");
        requestAnimationFrame(() => searchRef.current?.focus());
        return;
      }
      if (e.key === "Escape") {
        setModal(null);
        return;
      }
      if (typing || modal) return;
      if (e.code === "Space" && stateRef.current.profile) {
        e.preventDefault();
        void act("control", { action: "toggle" });
      }
      if ((e.metaKey || e.ctrlKey) && e.key === "ArrowRight") {
        e.preventDefault();
        void act("control", { action: "next" });
      }
      if ((e.metaKey || e.ctrlKey) && e.key === "ArrowLeft") {
        e.preventDefault();
        void act("control", { action: "previous" });
      }
      if ((e.metaKey || e.ctrlKey) && e.key === "l") {
        e.preventDefault();
        nav("now");
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [act, modal, nav]);
  const authenticated = !!state.profile;
  useEffect(() => {
    if (
      page === "collection" ||
      page === "dislikes" ||
      page === "releases" ||
      (page === "detail" &&
        detail?.type === "artist" &&
        !detail.id.startsWith("local-")) ||
      page === "now" ||
      page === "settings" ||
      (!authenticated &&
        !(page === "detail" && detail?.id.startsWith("local-")))
    )
      return;
    if (page === "search" && !query.trim()) {
      setSearchResult(null);
      setLoading(false);
      setError("");
      return;
    }
    const signature = JSON.stringify([
      page,
      detail?.id,
      query,
      searchType,
      searchPage,
      refreshKey,
      scope,
    ]);
    if (navigation.memory.read("contentSignature", "") === signature) return;
    const id = ++requestId.current;
    setError("");
    setLoading(true);
    const timeout = setTimeout(
      async () => {
        try {
          if (page === "search") {
            const data = await bridge.rpc<SearchResult>("search", {
              query: query.trim(),
              page: searchPage,
              type: searchType,
            });
            if (id === requestId.current) {
              setSearchResult((prev) =>
                searchPage > 0 && prev
                  ? {
                      ...data,
                      tracks: [...prev.tracks, ...data.tracks],
                      albums: [...prev.albums, ...data.albums],
                      artists: [...prev.artists, ...data.artists],
                      playlists: [...prev.playlists, ...data.playlists],
                    }
                  : data,
              );
            }
          } else if (page === "liked") {
            const data = await bridge.rpc<{ tracks: Track[]; total: number }>(
              "liked",
            );
            if (id === requestId.current)
              setContent({
                cards: [],
                tracks: data.tracks,
                total: data.total,
                title: "Мне нравится",
              });
          } else if (page === "detail" && detail && detail.id === "link") {
            setLoading(false);
            return;
          } else if (page === "detail" && detail) {
            const data = await bridge.rpc<Collection>("collection", {
              type: detail.type,
              id: detail.id,
              owner: detail.owner,
            });
            if (id === requestId.current)
              setContent({ cards: [], tracks: data.tracks, title: data.title });
          } else {
            const data = await bridge.rpc<Content>("home");
            if (id === requestId.current) setContent(data);
          }
        } catch (e) {
          if (id === requestId.current) setError((e as Error).message);
        } finally {
          if (id === requestId.current) {
            setLoading(false);
            navigation.memory.write("contentSignature", signature);
          }
        }
      },
      page === "search" ? 320 : 0,
    );
    return () => {
      clearTimeout(timeout);
      requestId.current++;
    };
  }, [
    authenticated,
    state.profile?.uid,
    state.demo,
    page,
    query,
    searchType,
    searchPage,
    detail,
    refreshKey,
    navigation.memory,
  ]);
  const openCard = (card: Card) => {
    navigation.navigate({ page: "detail", detail: card });
  };
  const play = async (tracks: Track[], index: number, source: string) => {
    if (
      state.output === "station" &&
      state.connection !== "connected" &&
      !state.demo
    ) {
      setModal("devices");
      return;
    }
    setBusy(true);
    await act("play", {
      tracks,
      index,
      source,
      collection:
        (page === "liked" || source === "Мне нравится") &&
        tracks.every((t) => !t.id.startsWith("local-"))
          ? "liked"
          : undefined,
    });
    setBusy(false);
  };
  const wave = async () => {
    setBusy(true);
    const result = await act("wave");
    setBusy(false);
    if (result) nav("home");
  };
  const current = state.playback.track;
  const rating = (track: Track): Track => ({
    ...track,
    ...(state.queue.tracks.find((t) => t.id === track.id) || {}),
    ...(state.playback.track?.id === track.id ? state.playback.track : {}),
    ...ratings[track.id],
  });
  const liked = (track: Track) => {
    return !!rating(track).liked;
  };
  const toggleLike = async (track: Track) => {
    if (ratingBusy.current.has(track.id)) return;
    ratingBusy.current.add(track.id);
    const value = !liked(track);
    const ok = await act("like", { id: track.id, liked: value });
    ratingBusy.current.delete(track.id);
    if (ok) {
      setRatings((prev) => ({
        ...prev,
        [track.id]: {
          ...prev[track.id],
          liked: value,
          ...(value ? { disliked: false } : {}),
        },
      }));
      setContent((prev) => ({
        ...prev,
        tracks:
          page === "collection" && !value
            ? prev.tracks.filter((t) => t.id !== track.id)
            : prev.tracks.map((t) =>
                t.id === track.id ? { ...t, liked: value } : t,
              ),
        total:
          page === "collection" && prev.total !== undefined
            ? Math.max(0, prev.total + (value ? 1 : -1))
            : prev.total,
      }));
      setSearchResult((prev) =>
        prev
          ? {
              ...prev,
              tracks: prev.tracks.map((t) =>
                t.id === track.id ? { ...t, liked: value } : t,
              ),
            }
          : null,
      );
      window.dispatchEvent(
        new CustomEvent("lad:rating-changed", {
          detail: {
            id: track.id,
            liked: value,
            ...(value ? { disliked: false } : {}),
          },
        }),
      );
      setState((prev) =>
        prev.playback.track?.id !== track.id
          ? prev
          : {
              ...prev,
              playback: {
                ...prev.playback,
                track: {
                  ...prev.playback.track,
                  liked: value,
                  ...(value ? { disliked: false } : {}),
                },
              },
            },
      );
    }
  };
  const toggleDislike = async (track: Track) => {
    if (
      track.source === "local" ||
      track.id.startsWith("local-") ||
      ratingBusy.current.has(track.id)
    )
      return false;
    ratingBusy.current.add(track.id);
    const value = !rating(track).disliked;
    const ok = await act("dislike", { id: track.id, disliked: value });
    ratingBusy.current.delete(track.id);
    if (!ok) return false;
    setRatings((prev) => ({
      ...prev,
      [track.id]: {
        ...prev[track.id],
        disliked: value,
        ...(value ? { liked: false } : {}),
      },
    }));
    window.dispatchEvent(
      new CustomEvent("lad:rating-changed", {
        detail: {
          id: track.id,
          disliked: value,
          ...(value ? { liked: false } : {}),
        },
      }),
    );
    setRefreshKey((x) => x + 1);
    notice(value ? "Не нравится · учтём в рекомендациях" : "Дизлайк снят");
    return true;
  };
  const add = async (track: Track, next = false) => {
    const ok = await act("queue", { action: "add", tracks: [track], next });
    if (ok) notice(next ? "Трек будет следующим" : "Добавлено в очередь");
  };
  return (
    <OrbitProvider className="lad-orbit" style={orbitTokens(theme)}>
      <TrackActionsProvider
        state={state}
        open={openCard}
        play={play}
        add={add}
        like={toggleLike}
        dislike={toggleDislike}
        rating={rating}
        act={act}
        notice={notice}
      >
        <CollectionActionsProvider
          state={state}
          open={openCard}
          play={play}
          act={act}
          notice={notice}
          pinned={pins.isPinned}
          toggle={pins.toggle}
          ready={pins.ready}
          albumSaved={albumSaved}
          albumReady={library?.scope === scope && !!library}
          likeAlbum={async (card) => {
            const liked = !albumSaved(card);
            const ok = await act("albumLike", { id: card.id, liked, card });
            if (
              ok &&
              stateRef.current.profile?.uid === state.profile?.uid &&
              stateRef.current.demo === state.demo
            ) {
              setRefreshKey((v) => v + 1);
              setLibrary((prev) =>
                prev?.scope === scope
                  ? {
                      ...prev,
                      albums: liked
                        ? [...prev.albums.filter((a) => a.id !== card.id), card]
                        : prev.albums.filter((a) => a.id !== card.id),
                    }
                  : prev,
              );
              setContent((prev) => ({
                ...prev,
                albums: liked
                  ? [
                      ...(prev.albums || []).filter((a) => a.id !== card.id),
                      card,
                    ]
                  : (prev.albums || []).filter((a) => a.id !== card.id),
              }));
              notice(
                liked
                  ? "Альбом добавлен в коллекцию"
                  : "Альбом убран из коллекции",
              );
            }
          }}
        >
          <div className="app-shell">
            <AudioEngine
              state={state}
              notice={notice}
              audioSettings={audioSettings}
            />
            <div className="titlebar" data-platform={bridge.platform}>
              <div className="titlebar-label">
                Лад <span>·</span> Orbit
              </div>
              {state.demo && (
                <span className="demo-badge">Демо · без звука</span>
              )}
            </div>
            <div className="workspace">
              <aside className="sidebar">
                <button
                  className="brand"
                  onClick={() => nav("home")}
                  aria-label="Лад — главная"
                >
                  <AudioLines size={30} strokeWidth={1.5} />
                  <span>лад</span>
                  <span className="brand-dot" />
                </button>
                <SideNav
                  label="Основная навигация"
                  value={page}
                  onValueChange={(value) => {
                    if (value === "wave")
                      authenticated ? void wave() : setModal("login");
                    else {
                      nav(value as Page);
                      if (value === "search")
                        requestAnimationFrame(() => searchRef.current?.focus());
                    }
                  }}
                  items={[
                    { value: "wave", label: "Моя волна", icon: <Radio /> },
                    { value: "home", label: "Для тебя", icon: <Disc3 /> },
                    { value: "search", label: "Поиск", icon: <Search /> },
                    {
                      value: "collection",
                      label: "Коллекция",
                      icon: <Library />,
                    },
                  ]}
                />
                <div className="sidebar-heading">
                  <span>ТВОЯ МУЗЫКА</span>
                  <IconButton
                    icon={Link}
                    label="Открыть ссылку Яндекс Музыки"
                    onClick={() => setModal("link")}
                  />
                </div>
                <div className="sidebar-playlists">
                  <NavItem
                    icon={Heart}
                    label="Мне нравится"
                    active={page === "liked"}
                    onClick={() =>
                      state.demo
                        ? nav("liked")
                        : openCard({
                            id: "local-all-liked",
                            type: "playlist",
                            title: "Мне нравится",
                            source: "local",
                          })
                    }
                  />
                  {pins.cards.map((card) => (
                    <PinnedShortcut
                      key={collectionKey(card)}
                      card={card}
                      active={
                        page === "detail" &&
                        !!detail &&
                        collectionKey(detail) === collectionKey(card)
                      }
                      open={openCard}
                    />
                  ))}
                  {authenticated && pins.ready && !pins.cards.length && (
                    <p className="sidebar-hint">
                      Закрепляй альбомы и плейлисты через их меню.
                    </p>
                  )}
                  {!authenticated && (
                    <p className="sidebar-hint">
                      Локальные плейлисты и альбомы можно закрепить через их
                      меню.
                    </p>
                  )}
                </div>
                <div className="sidebar-actions">
                  <NavItem
                    icon={FileText}
                    label="Сейчас играет"
                    active={page === "now"}
                    onClick={() => nav("now")}
                  />
                  <NavItem
                    icon={Settings}
                    label="Настройки"
                    active={page === "settings"}
                    onClick={() => nav("settings")}
                  />
                  {authenticated ? (
                    <div
                      className="account-summary"
                      aria-label="Аккаунт Яндекс Музыки"
                    >
                      <span className="account-avatar">
                        {state.profile!.name.slice(0, 1)}
                      </span>
                      <span className="min-w-0">
                        <strong>{state.profile!.name}</strong>
                        <small>
                          {state.demo
                            ? "Знакомство с «Ладом»"
                            : state.profile?.plus
                              ? "Яндекс Плюс"
                              : "Аккаунт Яндекс Музыки"}
                        </small>
                      </span>
                    </div>
                  ) : (
                    <button
                      className="account-button"
                      onClick={() => setModal("login")}
                    >
                      <span className="account-avatar">
                        <Headphones size={20} />
                      </span>
                      <span className="min-w-0">
                        <strong>Войти в Яндекс</strong>
                        <small>Твоя музыка и устройства</small>
                      </span>
                      <ChevronRight size={16} />
                    </button>
                  )}
                </div>
              </aside>
              <main
                className={clsx("main", page === "now" && "main-now")}
                data-page={page}
              >
                <header className="main-header">
                  <div className="flex items-center gap-2">
                    <IconButton
                      icon={ChevronLeft}
                      label={
                        page === "detail" &&
                        detail?.type === "artist" &&
                        artistView !== "overview"
                          ? "К исполнителю"
                          : page === "releases"
                            ? "Вернуться к подборке"
                            : "Назад"
                      }
                      onClick={() =>
                        page === "detail" &&
                        detail?.type === "artist" &&
                        artistView !== "overview"
                          ? setArtistView("overview")
                          : navigation.back()
                      }
                    />
                    <span className="header-location">
                      {
                        {
                          home: "Моя волна",
                          search: "Поиск",
                          collection: "Коллекция",
                          liked: "Мне нравится",
                          dislikes: "Мои дизлайки",
                          releases: "Новые релизы",
                          now: "Сейчас играет",
                          settings: "Настройки",
                          audio: "Звук",
                          downloads: "Скачанное",
                          equalizer: "Эквалайзер",
                          detail:
                            detail?.type === "artist"
                              ? artistView === "tracks"
                                ? "Все треки"
                                : artistView === "albums"
                                  ? "Альбомы"
                                  : "Исполнитель"
                              : detail?.type === "album"
                                ? "Альбом"
                                : "Плейлист",
                        }[page]
                      }
                    </span>
                  </div>
                  <button
                    className="device-selector"
                    onClick={() => setModal("devices")}
                  >
                    {state.output === "local" ? (
                      <Monitor size={18} />
                    ) : (
                      <Speaker size={18} />
                    )}
                    <span>
                      {state.output === "local"
                        ? bridge.platform === "darwin"
                          ? "Этот Mac"
                          : "Этот компьютер"
                        : deviceLabel(
                            state.devices.find((d) => d.id === state.deviceId),
                          )}
                    </span>
                    {state.output !== "local" && (
                      <span
                        aria-hidden="true"
                        className={clsx(
                          "status-dot",
                          (state.connection === "connected" || state.demo) &&
                            "status-connected",
                        )}
                      />
                    )}
                    <ChevronRight size={14} />
                  </button>
                  <IconButton
                    className="mobile-queue-button"
                    icon={ListMusic}
                    label="Показать очередь"
                    active={queueOpen}
                    onClick={() => setQueueOpen((value) => !value)}
                  />
                </header>
                <div
                  ref={navigation.scroller}
                  className={clsx(
                    "page-content",
                    page === "now" && "page-lyrics",
                    page === "home" && "page-wave",
                  )}
                >
                  <PageMemoryContext.Provider
                    value={navigation.memory}
                    key={scope + ":" + page + ":" + (detail?.id || "")}
                  >
                    {!authenticated &&
                    page !== "settings" &&
                    page !== "downloads" &&
                    page !== "audio" &&
                    page !== "equalizer" &&
                    page !== "collection" &&
                    !(page === "now" && current?.source === "local") &&
                    !(page === "detail" && detail?.id.startsWith("local-")) ? (
                      <Welcome
                        onLocal={() => nav("collection")}
                        onLogin={() => setModal("login")}
                        onDemo={() => {
                          void act("demo").then(() => {
                            nav("now");
                          });
                        }}
                      />
                    ) : page === "downloads" ? (
                      <DownloadsPage />
                    ) : page === "settings" ? (
                      <SettingsPage
                        state={state}
                        act={act}
                        theme={theme}
                        onTheme={setTheme}
                        onLogin={() => setModal("login")}
                        onDevices={() => setModal("devices")}
                        onDownloads={() => nav("downloads")}
                        onAudio={() => nav("audio")}
                        onLogout={() => {
                          void act("logout").then(() => nav("home"));
                        }}
                      />
                    ) : page === "audio" ? (
                      <AudioSettingsPage
                        state={state}
                        settings={audioSettings}
                        onChange={updateAudioSettings}
                        onTab={(tab) =>
                          nav(tab === "overview" ? "audio" : "equalizer")
                        }
                        notice={notice}
                      />
                    ) : page === "equalizer" ? (
                      <EqualizerPage
                        state={state}
                        settings={audioSettings}
                        onChange={updateAudioSettings}
                        onTab={(tab) =>
                          nav(tab === "overview" ? "audio" : "equalizer")
                        }
                        notice={notice}
                      />
                    ) : page === "releases" ? (
                      <NewReleases
                        key={`${scope}:all`}
                        full
                        open={openCard}
                        play={play}
                        notice={notice}
                      />
                    ) : page === "dislikes" ? (
                      <DislikesPage
                        state={state}
                        play={play}
                        undo={toggleDislike}
                      />
                    ) : page === "detail" &&
                      detail?.type === "artist" &&
                      !detail.id.startsWith("local-") ? (
                      <ArtistPage
                        key={`${scope}:${detail.id}`}
                        card={detail}
                        state={state}
                        open={openCard}
                        play={play}
                        changed={() => setRefreshKey((x) => x + 1)}
                        notice={notice}
                        view={artistView}
                        onViewChange={setArtistView}
                      />
                    ) : page === "collection" ? (
                      <>
                        {window.lad && <Button icon={DownloadIcon} variant="secondary" onClick={() => nav("downloads")}>Скачанное</Button>}
                        <CollectionBrowser
                        dislikes={() => nav("dislikes")}
                        state={state}
                        refresh={refreshKey}
                        open={openCard}
                        favorite={() => nav("liked")}
                        notice={notice}
                        tracksView={(tracks, title, compact, collectionId) => (
                          <TrackList
                            compact={compact}
                            tracks={tracks}
                            title={title}
                            source={title}
                            state={state}
                            play={async (ts, i, source) => {
                              if (collectionId?.startsWith("local-")) {
                                const all = await act<Collection>(
                                  "collection",
                                  {
                                    type: "playlist",
                                    id: collectionId,
                                  },
                                );
                                if (all) {
                                  const index = all.tracks.findIndex(
                                    (t) => t.id === ts[i].id,
                                  );
                                  if (index >= 0)
                                    await play(all.tracks, index, source);
                                }
                              } else await play(ts, i, source);
                            }}
                            add={add}
                            like={toggleLike}
                          />
                        )}
                      />
                      </>
                    ) : page === "now" ? (
                      <LyricsPage
                        track={current}
                        state={state}
                        theme={theme}
                        notice={notice}
                        seek={(value) =>
                          void act("control", { action: "seek", value })
                        }
                        onBrowse={() => nav("home")}
                        toggleLike={() => current && void toggleLike(current)}
                      />
                    ) : (
                      <>
                        {page === "search" ? (
                          <>
                            <div className="page-heading">
                              <span className="eyebrow">
                                НАЙДЁТСЯ ТО, ЧТО ХОЧЕТСЯ
                              </span>
                              <h1>Поиск музыки</h1>
                            </div>
                            <div
                              className="lad-search"
                              ref={(node) => {
                                searchRef.current =
                                  node?.querySelector("input") ?? null;
                              }}
                            >
                              <SearchField
                                label="Поиск музыки"
                                value={query}
                                shortcut={bridge.platform === "darwin" ? "⌘ K" : "Ctrl K"}
                                placeholder="Трек, альбом, исполнитель…"
                                onValueChange={(value) => {
                                  setQuery(value);
                                  setSearchPage(0);
                                }}
                              />
                            </div>
                            <FilterChips
                              label="Тип поиска"
                              value={searchType}
                              onValueChange={(value) => {
                                setSearchType(value);
                                setSearchPage(0);
                              }}
                              options={[
                                { value: "all", label: "Всё" },
                                { value: "track", label: "Треки" },
                                { value: "album", label: "Альбомы" },
                                { value: "artist", label: "Исполнители" },
                                { value: "playlist", label: "Плейлисты" },
                              ]}
                            />
                          </>
                        ) : page === "home" ? (
                          <Container
                            material="surface"
                            className="home-hero wave-home"
                          >
                            <WaveBackdrop
                              cover={current?.cover}
                              playing={state.playback.playing}
                              local={state.output === "local"}
                              remote={
                                state.output === "station" &&
                                state.connection === "connected" &&
                                !state.demo
                                  ? state.playback
                                  : undefined
                              }
                              intensity={theme.waveIntensity}
                              smoothing={theme.waveSmoothing}
                              quality={theme.waveQuality}
                            />
                            <div className="wave-heading">
                              <span className="eyebrow">ТВОЙ РИТМ</span>
                              <h1>Моя волна</h1>
                            </div>
                            {current ? (
                              <WaveNowPlaying
                                state={state}
                                theme={theme}
                                onExpand={() => nav("now")}
                              />
                            ) : (
                              <div className="wave-empty">
                                <Art
                                  item={{ id: "orbit-hero", art: 0 }}
                                  size="lg"
                                />
                                <p>
                                  Знакомое и новое.
                                  <br />В твоём настроении.
                                </p>
                              </div>
                            )}
                            <div className="wave-home-controls">
                              <Button
                                icon={
                                  state.queue.source.startsWith("Моя волна") &&
                                  state.queue.owned &&
                                  state.playback.playing
                                    ? Pause
                                    : Play
                                }
                                onClick={() =>
                                  state.queue.source.startsWith("Моя волна") &&
                                  state.queue.owned
                                    ? void act("control", { action: "toggle" })
                                    : void wave()
                                }
                                loading={busy}
                              >
                                {state.queue.source.startsWith("Моя волна") &&
                                state.queue.owned
                                  ? state.playback.playing
                                    ? "Пауза"
                                    : "Продолжить волну"
                                  : "Включить Мою волну"}
                              </Button>
                              <Button
                                variant="secondary"
                                icon={SlidersHorizontal}
                                onClick={() => setModal("wave")}
                              >
                                Настроить
                              </Button>
                            </div>
                          </Container>
                        ) : page === "liked" ? (
                          <div className="collection-heading">
                            <span className="liked-cover">
                              <Heart size={54} strokeWidth={1.2} />
                            </span>
                            <div>
                              <span className="eyebrow">ТВОЯ КОЛЛЕКЦИЯ</span>
                              <h1>Мне нравится</h1>
                              <p>
                                {content.total ?? content.tracks.length} треков
                                · из Яндекс Музыки
                              </p>
                            </div>
                          </div>
                        ) : (
                          <CollectionHeading card={detail}>
                            {detail && <Art item={detail} size="md" />}
                            <div className="collection-details">
                              <span className="eyebrow">
                                {detail?.type === "artist"
                                  ? "ИСПОЛНИТЕЛЬ"
                                  : detail?.type === "album"
                                    ? "АЛЬБОМ"
                                    : "ПЛЕЙЛИСТ"}
                              </span>
                              <h1>{content.title || detail?.title}</h1>
                              <p>
                                {detail?.subtitle ||
                                  `${content.tracks.length} треков`}
                              </p>
                            </div>
                            {detail && <CollectionControls card={detail} />}
                          </CollectionHeading>
                        )}
                        {loading ? (
                          <Skeleton />
                        ) : error ? (
                          <Empty
                            icon={AlertCircle}
                            title="Не удалось загрузить музыку"
                            action={
                              <Button
                                icon={RefreshCw}
                                variant="secondary"
                                onClick={() => setRefreshKey((x) => x + 1)}
                              >
                                Повторить
                              </Button>
                            }
                          >
                            {error}
                          </Empty>
                        ) : page === "search" ? (
                          <>
                            {!query.trim() ? (
                              <Empty icon={Search} title="С чего начнём?">
                                Введи название. Можно найти трек, целый альбом
                                или чужой плейлист.
                              </Empty>
                            ) : (
                              searchResult && (
                                <>
                                  {searchResult.tracks.length > 0 && (
                                    <TrackList
                                      tracks={searchResult.tracks}
                                      title="Треки"
                                      state={state}
                                      source={`Поиск: ${query}`}
                                      play={play}
                                      add={add}
                                      like={toggleLike}
                                    />
                                  )}
                                  {[
                                    ["Исполнители", searchResult.artists],
                                    ["Альбомы", searchResult.albums],
                                    ["Плейлисты", searchResult.playlists],
                                  ].map(
                                    ([title, list]) =>
                                      (list as Card[]).length > 0 && (
                                        <CardGrid
                                          key={title as string}
                                          gallery={searchType === "all"}
                                          title={title as string}
                                          cards={list as Card[]}
                                          open={openCard}
                                        />
                                      ),
                                  )}
                                  {!searchResult.tracks.length &&
                                    !searchResult.albums.length &&
                                    !searchResult.playlists.length &&
                                    !searchResult.artists.length && (
                                      <Empty
                                        icon={Search}
                                        title="Ничего не нашлось"
                                      >
                                        Попробуй другое название или имя
                                        исполнителя.
                                      </Empty>
                                    )}
                                  {((searchType === "track" &&
                                    searchResult.tracks.length > 0 &&
                                    searchResult.tracks.length <
                                      searchResult.total) ||
                                    (searchType !== "all" &&
                                      searchType !== "track" &&
                                      [
                                        searchResult.artists,
                                        searchResult.albums,
                                        searchResult.playlists,
                                      ].some((x) => x.length > 0))) && (
                                    <Button
                                      variant="secondary"
                                      onClick={() =>
                                        setSearchPage((x) => x + 1)
                                      }
                                    >
                                      Показать ещё
                                    </Button>
                                  )}
                                </>
                              )
                            )}
                          </>
                        ) : (
                          <>
                            {page === "home" && (
                              <NewReleases
                                onExpand={() => nav("releases")}
                                key={scope}
                                open={openCard}
                                play={play}
                                notice={notice}
                              />
                            )}
                            {page === "home" && content.cards.length > 0 && (
                              <CardGrid
                                title="Собрано для тебя"
                                gallery
                                cards={content.cards.slice(0, 8)}
                                open={openCard}
                              />
                            )}
                            <TrackList
                              ranked={
                                page === "home" &&
                                content.tracksTitle === "Сейчас в чарте"
                              }
                              tracks={content.tracks}
                              title={
                                page === "home"
                                  ? content.tracksTitle || "Треки для тебя"
                                  : page === "liked"
                                    ? "Любимые треки"
                                    : "Треки"
                              }
                              state={state}
                              source={
                                page === "home"
                                  ? content.tracksTitle || "Треки для тебя"
                                  : content.title || "Треки"
                              }
                              play={play}
                              add={add}
                              like={toggleLike}
                            />
                            {page === "liked" &&
                            content.total &&
                            content.tracks.length < content.total ? (
                              <Button
                                variant="secondary"
                                onClick={async () => {
                                  setBusy(true);
                                  const data = await act<{ tracks: Track[] }>(
                                    "liked",
                                    {
                                      offset: content.tracks.length,
                                    },
                                  );
                                  if (data)
                                    setContent((prev) => ({
                                      ...prev,
                                      tracks: [...prev.tracks, ...data.tracks],
                                    }));
                                  setBusy(false);
                                }}
                                loading={busy}
                              >
                                Показать ещё
                              </Button>
                            ) : null}
                          </>
                        )}
                      </>
                    )}
                  </PageMemoryContext.Provider>
                </div>
              </main>
              {queueOpen &&
                (authenticated ||
                  !!current?.source ||
                  state.queue.tracks.some((t) => t.source === "local")) && (
                  <QueuePanel
                    state={state}
                    act={act}
                    close={() => setQueueOpen(false)}
                  />
                )}
            </div>
            <MobileDock
              state={state}
              act={act}
              onOpen={() => nav("now")}
              onLike={() => current && void toggleLike(current)}
            >
              <div
                className="lad-mobile-navigation"
                onClick={(event) => {
                  const link = (
                    event.target as HTMLElement
                  ).closest<HTMLAnchorElement>('a[href^="#"]');
                  if (link && !event.defaultPrevented) {
                    event.preventDefault();
                    nav(link.hash.slice(1) as Page);
                  }
                }}
              >
                <TabBar
                  label="Разделы Лада"
                  value={
                    page === "audio" || page === "equalizer"
                      ? "settings"
                      : ["now", "detail", "liked"].includes(page)
                        ? "home"
                        : page
                  }
                  onValueChange={(value) => nav(value as Page)}
                  items={[
                    {
                      value: "home",
                      label: "Для тебя",
                      icon: <Disc3 />,
                      href: "#home",
                    },
                    {
                      value: "search",
                      label: "Поиск",
                      icon: <Search />,
                      href: "#search",
                    },
                    {
                      value: "collection",
                      label: "Коллекция",
                      icon: <Library />,
                      href: "#collection",
                    },
                    {
                      value: "settings",
                      label: "Настройки",
                      icon: <Settings />,
                      href: "#settings",
                    },
                  ]}
                />
              </div>
            </MobileDock>
            {queueOpen &&
              (authenticated ||
                !!current?.source ||
                state.queue.tracks.some((t) => t.source === "local")) && (
                <button
                  className="queue-dismiss"
                  aria-label="Закрыть очередь"
                  onClick={() => setQueueOpen(false)}
                />
              )}
            <Player
              state={state}
              act={act}
              onLyrics={() => nav("now")}
              onQueue={() => setQueueOpen((x) => !x)}
              queueOpen={queueOpen}
              onDevice={() => setModal("devices")}
              like={() => current && void toggleLike(current)}
              dislike={() => current && void toggleDislike(current)}
            />
            {modal === "wave" && (
              <WaveSettingsModal
                close={() => setModal(null)}
                demo={state.demo}
              />
            )}
            {modal === "login" && (
              <LoginModal
                close={() => setModal(null)}
                notice={notice}
                act={act}
                state={state}
              />
            )}
            {modal === "devices" && (
              <DeviceModal
                state={state}
                act={act}
                close={() => setModal(null)}
                login={() => setModal("login")}
              />
            )}
            {modal === "link" && (
              <LinkModal
                close={() => setModal(null)}
                act={act}
                onResult={(data) => {
                  setLoading(false);
                  setError("");
                  navigation.navigate(
                    {
                      page: "detail",
                      detail: {
                        id: "link",
                        type: "playlist",
                        title: data.title,
                      },
                    },
                    {
                      content: {
                        cards: [],
                        tracks: data.tracks,
                        title: data.title,
                      },
                    },
                  );
                  setModal(null);
                }}
              />
            )}
            {toast && (
              <ToastViewport className="lad-toast">
                <Toast
                  title={toast}
                  icon={<Info size={18} />}
                  glass
                  onDismiss={() => setToast("")}
                  dismissLabel="Закрыть уведомление"
                />
              </ToastViewport>
            )}
          </div>
        </CollectionActionsProvider>
      </TrackActionsProvider>
    </OrbitProvider>
  );
}
function NavItem({
  icon: Icon,
  label,
  active,
  onClick,
}: {
  icon: typeof Search;
  label: string;
  active?: boolean;
  onClick: () => void;
}) {
  return (
    <OrbitButton
      variant={active ? "tonal" : "ghost"}
      className={clsx("nav-item", active && "selected")}
      leading={<Icon size={20} />}
      aria-current={active ? "page" : undefined}
      onClick={onClick}
    >
      {label}
    </OrbitButton>
  );
}

function Welcome({
  onLocal,
  onLogin,
  onDemo,
}: {
  onLocal: () => void;
  onLogin: () => void;
  onDemo: () => void;
}) {
  return (
    <div className="welcome">
      <div className="welcome-copy">
        <span className="eyebrow">НЕОФИЦИАЛЬНЫЙ КЛИЕНТ ЯНДЕКС МУЗЫКИ</span>
        <h1>
          Музыка здесь.
          <br />
          Звук — где хочешь.
        </h1>
        <p>
          Твоя коллекция, очередь и слова любимых песен.
          <br />
          Слушай на компьютере. Включай на Станции.
        </p>
        <div className="welcome-actions">
          <Button icon={ArrowUpRight} onClick={onLogin}>
            Войти в Яндекс
          </Button>
          <Button variant="secondary" onClick={onLocal}>
            Музыка на устройстве
          </Button>
          <Button icon={Play} variant="secondary" onClick={onDemo}>
            Посмотреть демо
          </Button>
        </div>
        <span className="welcome-note">
          Твой аккаунт и подписка Яндекс Плюс · без Bluetooth
        </span>
      </div>
      <div className="welcome-visual">
        <Art item={{ id: "welcome", art: 0 }} size="lg" />
        <div className="welcome-device">
          <span className="device-icon">
            <Speaker size={24} />
          </span>
          <div>
            <strong>Станция Миди</strong>
            <small>Музыка по локальной сети</small>
          </div>
          <AudioLines size={22} />
        </div>
      </div>
      <div className="welcome-features">
        {[
          [
            ListMusic,
            "Очередь под рукой",
            "Собирай, меняй порядок, добавляй следом.",
          ],
          [
            FileText,
            "Слова в такт",
            "Синхронный текст, когда он есть у Яндекса.",
          ],
          [Monitor, "Одно приложение", "Компьютер и Станция в одном плеере."],
        ].map(([Icon, title, text]) => {
          const I = Icon as typeof ListMusic;
          return (
            <div key={title as string}>
              <I size={22} />
              <h3>{title as string}</h3>
              <p>{text as string}</p>
            </div>
          );
        })}
      </div>
    </div>
  );
}
function PinnedShortcut({
  card,
  active,
  open,
}: {
  card: Card;
  active: boolean;
  open: (card: Card) => void;
}) {
  const actions = useCollectionActions();
  return (
    <button
      className={clsx("playlist-shortcut", active && "selected")}
      onClick={() => open(card)}
      onContextMenu={(event) => actions.menu(event, card)}
    >
      <Art item={card} size="xs" />
      <span className="min-w-0">
        <strong>{card.title}</strong>
        <small>{card.type === "album" ? "Альбом" : "Плейлист"}</small>
      </span>
      <Pin className="shortcut-pin" size={12} aria-hidden="true" />
    </button>
  );
}
function CollectionHeading({
  card,
  children,
}: {
  card: Card | null;
  children: ReactNode;
}) {
  const actions = useCollectionActions();
  return (
    <div
      className="collection-heading"
      onContextMenu={(event) => card && actions.menu(event, card)}
    >
      {children}
    </div>
  );
}
function CardGrid({
  title,
  cards,
  open,
  gallery = false,
}: {
  gallery?: boolean;
  title: string;
  cards: Card[];
  open: (card: Card) => void;
}) {
  const actions = useCollectionActions();
  return (
    <section className="music-section">
      <h2>{title}</h2>
      {cards.length ? (
        <CardCollection gallery={gallery} label={title}>
          {cards.map((card, i) => (
            <button
              className="music-card"
              key={`${card.type}:${card.owner}:${card.id}:${i}`}
              onClick={() => open(card)}
              onContextMenu={(event) => actions.menu(event, card)}
            >
              <div className="relative">
                <Art item={card} />
                <span className="card-play">
                  <ArrowUpRight size={20} />
                </span>
              </div>
              <strong>{card.title}</strong>
              <small>{card.subtitle}</small>
            </button>
          ))}
        </CardCollection>
      ) : (
        <Empty icon={Library} title="Здесь пока пусто">
          Сохранённые альбомы и плейлисты появятся после обновления коллекции.
        </Empty>
      )}
    </section>
  );
}
function CardCollection({
  gallery,
  label,
  children,
}: {
  gallery: boolean;
  label: string;
  children: ReactNode;
}) {
  return gallery ? (
    <HorizontalGallery className="card-grid" label={label}>
      {children}
    </HorizontalGallery>
  ) : (
    <div className="card-grid">{children}</div>
  );
}
function TrackList({
  tracks,
  title,
  state,
  source,
  play,
  add,
  like,
  compact = false,
  ranked = false,
}: {
  ranked?: boolean;
  compact?: boolean;
  tracks: Track[];
  title: string;
  state: State;
  source: string;
  play: (tracks: Track[], index: number, source: string) => void;
  add: (track: Track, next?: boolean) => void;
  like: (track: Track) => void;
}) {
  const [filter, setFilter] = usePageState(`track-filter:${source}`, "");
  const actions = useTrackActions();
  const filtered = tracks
    .map((track, index) => ({ track, index }))
    .filter(({ track }) =>
      (track.title + " " + track.artist)
        .toLowerCase()
        .includes(filter.toLowerCase()),
    );
  return (
    <section className={clsx("music-section", compact && "compact-tracks")}>
      {!compact && (
        <div className="section-title">
          <h2>{title}</h2>
          <div className="flex items-center gap-2">
            {tracks.length > 8 && (
              <label className="inline-search">
                <Search size={16} />
                <input
                  value={filter}
                  onChange={(e) => setFilter(e.target.value)}
                  placeholder="В списке"
                  aria-label="Поиск в списке"
                />
              </label>
            )}
            {tracks.length > 0 && (
              <Button
                variant="tonal"
                icon={Play}
                onClick={() => play(tracks, 0, source)}
              >
                Слушать
              </Button>
            )}
          </div>
        </div>
      )}
      {!tracks.length ? (
        <Empty title="Пока нет треков">
          Они появятся здесь, когда ты добавишь музыку в коллекцию.
        </Empty>
      ) : (
        <div className="track-list">
          {filtered.map(({ track: t, index }) => (
            <div
              key={`${t.id}:${index}`}
              onContextMenu={(e) =>
                actions.menu(e, t, () => play(tracks, index, source))
              }
              className={clsx(
                "track-row",
                state.playback.track?.id === t.id && "track-current",
                (t.available === false ||
                  (state.blockExplicit && t.explicit)) &&
                  "track-unavailable",
              )}
            >
              <button
                className="track-play"
                data-ranked={ranked ? "true" : undefined}
                onClick={() => play(tracks, index, source)}
                aria-label={`Включить ${t.title}`}
                disabled={
                  t.available === false || (state.blockExplicit && t.explicit)
                }
              >
                {state.playback.track?.id === t.id && state.playback.playing ? (
                  <AudioLines size={16} />
                ) : (
                  <>
                    {ranked && !compact && (
                      <span className="track-number">{index + 1}</span>
                    )}
                    <Play size={16} className="track-play-icon" />
                  </>
                )}
              </button>
              <Art item={t} size="xs" />
              <div className="track-name">
                <TrackMetadata track={t} />
              </div>
              <span className="track-album">
                <TrackAlbumLink track={t}>{t.album}</TrackAlbumLink>
              </span>
              <span className="track-duration">{duration(t.duration)}</span>
              <LikeButton
                identity={t.id}
                active={!!actions.rating(t).liked}
                aria-label={
                  actions.rating(t).liked
                    ? "Убрать из любимых"
                    : "Добавить в любимые"
                }
                onClick={() => like(t)}
                className="track-like"
              />
              <IconButton
                icon={Plus}
                label={`Добавить ${t.title} в очередь`}
                onClick={(e) =>
                  actions.menu(e, t, () => play(tracks, index, source))
                }
              />
            </div>
          ))}
        </div>
      )}
    </section>
  );
}
type Act = <T = any>(
  method: string,
  params?: Record<string, unknown>,
) => Promise<T | undefined>;
function usePosition(playback: State["playback"], output: State["output"]) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 100);
    return () => clearInterval(t);
  }, []);
  const elapsed = playback.playing
    ? Math.max(0, (now - playback.positionAt) / 1000)
    : 0;
  return Math.min(
    playback.duration || 0,
    Math.max(
      0,
      playback.position +
        (output === "station" ? Math.min(elapsed, 4) : elapsed),
    ),
  );
}
function WaveNowPlaying({
  state,
  theme,
  onExpand,
}: {
  state: State;
  theme: Theme;
  onExpand: () => void;
}) {
  const t = state.playback.track!;
  const actions = useTrackActions();
  const [lyrics, setLyrics] = useState<Lyrics | null>(null);
  const [loading, setLoading] = useState(true);
  const position = usePosition(state.playback, state.output);
  useEffect(() => {
    let cancelled = false;
    setLyrics(null);
    setLoading(true);
    void bridge
      .rpc<Lyrics>("lyrics", { id: t.id })
      .then((value) => {
        if (!cancelled) setLyrics(value);
      })
      .catch(() => {})
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [t.id, state.demo]);
  const index = lyrics?.synced
    ? lyrics.lines.reduce(
        (last, line, i) =>
          line.time !== null && line.time <= position + theme.lyricOffset
            ? i
            : last,
        -1,
      )
    : -1;
  const lines =
    lyrics?.lines.slice(Math.max(0, index), Math.max(0, index) + 2) || [];
  return (
    <section
      className="wave-now-playing"
      aria-label="Сейчас в Моей волне"
      onContextMenu={(e) => actions.menu(e, t)}
    >
      <Art item={t} size="lg" />
      <div className="wave-track-meta">
        <TrackMetadata track={t} />
      </div>
      <div
        className="wave-lyrics"
        aria-label={
          lyrics?.synced ? "Синхронный текст в карточке" : "Текст в карточке"
        }
      >
        {lines.length ? (
          lines.map((line, i) => (
            <div
              key={`${t.id}:${index}:${i}`}
              className={clsx(i === 0 && "wave-lyric-current")}
            >
              {line.text}
            </div>
          ))
        ) : (
          <span>
            {loading ? "Загружаю текст…" : "У этого трека пока нет текста"}
          </span>
        )}
      </div>
      <button className="wave-expand" onClick={onExpand}>
        Открыть полный текст <ArrowUpRight size={14} />
      </button>
    </section>
  );
}
function Player({
  state,
  act,
  onLyrics,
  onQueue,
  queueOpen,
  onDevice,
  like,
  dislike,
}: {
  state: State;
  act: Act;
  onLyrics: () => void;
  onQueue: () => void;
  queueOpen: boolean;
  onDevice: () => void;
  like: () => void;
  dislike: () => void;
}) {
  const actions = useTrackActions();
  const p = state.playback,
    position = usePosition(p, state.output);
  const t = p.track;
  const [volume, setVolume] = useState(p.volume);
  const volumeEditing = useRef(false);
  const audibleVolume = useRef(p.volume || 0.4);
  useEffect(() => {
    if (!volumeEditing.current) setVolume(p.volume);
    if (p.volume > 0) audibleVolume.current = p.volume;
  }, [p.volume]);
  const commitVolume = (value: number) => {
    volumeEditing.current = false;
    setVolume(value);
    if (value > 0) audibleVolume.current = value;
    void act("control", { action: "volume", value });
  };
  return (
    <div className="player-dock">
      {t && (
        <div className="player-wash" aria-hidden="true">
          <Art item={t} size="lg" />
        </div>
      )}
      <footer className="player">
        <div
          className="player-track"
          onContextMenu={(e) => t && actions.menu(e, t)}
        >
          {t ? (
            <>
              <button
                className="shrink-0"
                onClick={onLyrics}
                aria-label="Открыть текст текущего трека"
              >
                <Art item={t} size="sm" />
              </button>
              <div className="player-track-name">
                <TrackMetadata track={t} />
              </div>
              <PlayerDownload track={t} enabled={!state.demo && !!state.hasMusicSession} />
            </>
          ) : (
            <>
              <span className="idle-cover">
                <Music2 size={23} />
              </span>
              <div>
                <strong>Твоя музыка ждёт</strong>
                <small>Выбери, с чего начать</small>
              </div>
            </>
          )}
        </div>
        <div className="player-center">
          <div className="player-controls">
            <IconButton
              icon={Shuffle}
              label="Перемешать очередь"
              active={state.queue.shuffled}
              disabled={!state.queue.tracks.length}
              onClick={() =>
                void act("control", {
                  action: "shuffle",
                  value: !state.queue.shuffled,
                })
              }
            />
            <IconButton
              icon={SkipBack}
              label="Предыдущий трек"
              disabled={!t}
              onClick={() => void act("control", { action: "previous" })}
            />
            <OrbitButton
              className="main-play"
              iconOnly
              size="lg"
              aria-label={p.playing ? "Пауза" : "Продолжить"}
              disabled={!t && !state.queue.tracks.length}
              onClick={() => void act("control", { action: "toggle" })}
            >
              {p.transitioning ? (
                <LoaderCircle size={22} className="animate-spin" />
              ) : p.playing ? (
                <Pause size={22} fill="currentColor" />
              ) : (
                <Play size={22} fill="currentColor" />
              )}
            </OrbitButton>
            <IconButton
              icon={SkipForward}
              label="Следующий трек"
              disabled={!t}
              onClick={() => void act("control", { action: "next" })}
            />
            <IconButton
              icon={state.queue.repeat === "one" ? Repeat1 : Repeat}
              label={`Повтор: ${{ off: "выключен", one: "трек", all: "вся очередь" }[state.queue.repeat]}`}
              active={state.queue.repeat !== "off"}
              disabled={!state.queue.tracks.length}
              onClick={() =>
                void act("control", {
                  action: "repeat",
                  value:
                    state.queue.repeat === "off"
                      ? "all"
                      : state.queue.repeat === "all"
                        ? "one"
                        : "off",
                })
              }
            />
          </div>
          <div className="player-feedback-row">
            {t && t.source !== "local" && !t.id.startsWith("local-") ? (
              <IconButton
                icon={HeartOff}
                className="dislike-button"
                label={t.disliked ? "Снять дизлайк" : "Не нравится"}
                aria-pressed={!!t.disliked}
                onClick={dislike}
              />
            ) : (
              <span className="feedback-placeholder" aria-hidden="true" />
            )}
            <TrackProgress
              playing={p.playing}
              position={position}
              length={p.duration}
              resetKey={`${t?.queueEntryId || t?.id || ""}:${state.output}`}
              seek={(value) => act("control", { action: "seek", value })}
            />
            <LikeButton
              identity={t?.id}
              active={!!t?.liked}
              aria-label={t?.liked ? "Убрать из любимых" : "Добавить в любимые"}
              disabled={!t}
              onClick={like}
            />
          </div>
        </div>
        <div className="player-right">
          <div
            className="volume-control volume-capsule"
            data-value-inside={volume >= 0.32}
            style={
              {
                "--volume-level": `${volume * 100}%`,
                "--volume-inset": `${48 * (1 - volume)}px`,
              } as CSSProperties
            }
          >
            <span className="volume-capsule-fill" aria-hidden="true">
              <span />
            </span>
            <IconButton
              icon={volume === 0 ? VolumeX : Volume2}
              label={volume === 0 ? "Включить звук" : "Выключить звук"}
              onClick={() =>
                commitVolume(volume === 0 ? audibleVolume.current : 0)
              }
            />
            <input
              aria-label="Громкость"
              aria-valuetext={`${Math.round(volume * 100)}%`}
              type="range"
              min="0"
              max="1"
              step="0.01"
              value={volume}
              onPointerDown={() => {
                volumeEditing.current = true;
              }}
              onChange={(e) => setVolume(Number(e.target.value))}
              onPointerUp={(e) => commitVolume(Number(e.currentTarget.value))}
              onPointerCancel={() => {
                volumeEditing.current = false;
                setVolume(p.volume);
              }}
              onKeyUp={(e) => commitVolume(Number(e.currentTarget.value))}
            />
            <output className="volume-value" aria-hidden="true">
              {Math.round(volume * 100)}%
            </output>
            {volume <= 0.68 && (
              <span className="volume-capsule-max" aria-hidden="true">
                100%
              </span>
            )}
          </div>
          <span className="player-divider" />
          <IconButton icon={FileText} label="Текст песни" onClick={onLyrics} />
          <IconButton
            icon={ListMusic}
            label="Показать очередь"
            active={queueOpen}
            onClick={onQueue}
          />
          <IconButton
            icon={state.output === "local" ? Monitor : Speaker}
            label="Устройство воспроизведения"
            onClick={onDevice}
          />
        </div>
      </footer>
    </div>
  );
}
function LyricsPage({
  track,
  state,
  theme,
  notice,
  seek,
  onBrowse,
  toggleLike,
}: {
  track: Track | null;
  state: State;
  theme: Theme;
  notice: (message: string) => void;
  seek: (position: number) => void;
  onBrowse: () => void;
  toggleLike: () => void;
}) {
  const actions = useTrackActions();
  const [lyrics, setLyrics] = useState<Lyrics | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const changed = () => setRetry((v) => v + 1);
    window.addEventListener("lad:lyrics-changed", changed);
    return () => window.removeEventListener("lad:lyrics-changed", changed);
  }, []);
  const position = usePosition(state.playback, state.output);
  const active = useRef<HTMLButtonElement | null>(null);
  const manualUntil = useRef(0);
  const [following, setFollowing] = useState(true);
  useEffect(() => {
    setLyrics(null);
    setError("");
    if (!track) return;
    let cancelled = false;
    setLoading(true);
    void bridge
      .rpc<Lyrics>("lyrics", { id: track.id })
      .then((data) => {
        if (!cancelled) setLyrics(data);
      })
      .catch((e) => {
        if (!cancelled) setError(e.message);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [track?.id, state.demo, retry]);
  const currentLine = lyrics?.synced
    ? lyrics.lines.reduce(
        (last, line, i) =>
          line.time !== null && line.time <= position + theme.lyricOffset
            ? i
            : last,
        -1,
      )
    : -1;
  useEffect(() => {
    if (Date.now() > manualUntil.current) {
      active.current?.scrollIntoView({ block: "center", behavior: "smooth" });
      setFollowing(true);
    }
  }, [currentLine]);
  if (!track)
    return (
      <Empty
        icon={FileText}
        title="У каждой песни свои слова"
        action={
          <Button icon={Search} onClick={onBrowse}>
            Выбрать музыку
          </Button>
        }
      >
        Включи трек — обложка и текст появятся здесь.
      </Empty>
    );
  return (
    <div className="now-playing">
      <div
        className="now-heading"
        onContextMenu={(e) => actions.menu(e, track)}
      >
        <div>
          <span className="eyebrow">СЕЙЧАС ИГРАЕТ</span>
          <h1 aria-label={track.title}>
            <TrackAlbumLink track={track}>{track.title}</TrackAlbumLink>{" "}
            <ExplicitBadge track={track} />
          </h1>
          <p>
            <ArtistLinks track={track} />
            {track.album && (
              <>
                {" "}
                · <TrackAlbumLink track={track}>{track.album}</TrackAlbumLink>
              </>
            )}
          </p>
        </div>
        <LikeButton
          identity={track.id}
          aria-label="Отметить текущий трек"
          active={!!track.liked}
          onClick={toggleLike}
        />
      </div>
      <div className="now-meta">
        <Art item={track} size="sm" />
        <span>
          {state.demo
            ? "Демонстрация · без звука"
            : state.output === "station"
              ? deviceLabel(state.devices.find((d) => d.id === state.deviceId))
              : "Звучит на компьютере"}
        </span>
        <span className="now-meta-line" />
        {lyrics?.synced ? (
          <span>
            <FileText size={14} /> Синхронный текст
          </span>
        ) : lyrics?.lines.length ? (
          <span>Текст без временных меток</span>
        ) : null}
      </div>
      <div
        className="lyrics-scroll"
        onWheel={() => {
          manualUntil.current = Date.now() + 6000;
          setFollowing(false);
        }}
      >
        {loading ? (
          <div className="lyrics-skeleton">
            <Skeleton />
          </div>
        ) : error ? (
          <Empty
            icon={AlertCircle}
            title="Не удалось загрузить текст"
            action={
              <Button
                icon={RefreshCw}
                variant="secondary"
                onClick={() => setRetry((x) => x + 1)}
              >
                Повторить
              </Button>
            }
          >
            {error}
          </Empty>
        ) : !lyrics?.lines.length ? (
          <div className="no-lyrics">
            <Art item={track} size="lg" />
            <h2>У этого трека пока нет текста</h2>
            <p>Когда Яндекс добавит слова, они появятся здесь.</p>
          </div>
        ) : (
          <div className="lyric-lines">
            {lyrics.lines.map((line, i) => (
              <button
                key={`${line.time}:${i}`}
                ref={i === currentLine ? active : undefined}
                className={clsx(
                  "lyric-line",
                  i === currentLine && "lyric-active",
                  i < currentLine && "lyric-past",
                  !lyrics.synced && "lyric-plain",
                )}
                disabled={!lyrics.synced || line.time === null}
                title={lyrics.synced ? "Перейти к этой строке" : undefined}
                onClick={() => {
                  if (line.time !== null) {
                    manualUntil.current = 0;
                    seek(Math.max(0, line.time - theme.lyricOffset));
                  }
                }}
              >
                {line.text || "···"}
              </button>
            ))}
          </div>
        )}
      </div>
      <div className="lyrics-footer">
        <span>
          {state.demo
            ? "Авторский демо-текст Лад"
            : lyrics?.writers?.length
              ? `Авторы: ${lyrics.writers.join(", ")}`
              : "Текст предоставляется Яндекс Музыкой"}
          {lyrics?.provider ? ` · ${lyrics.provider}` : ""}
        </span>
        {!following && lyrics?.synced && (
          <button
            onClick={() => {
              manualUntil.current = 0;
              active.current?.scrollIntoView({
                block: "center",
                behavior: "smooth",
              });
              setFollowing(true);
            }}
          >
            К текущей строке <ArrowDown size={14} />
          </button>
        )}
      </div>
    </div>
  );
}
type WavePreference = {
  key: string;
  name: string;
  selected: string;
  values: { value: string; name: string }[];
};
function WaveSettingsModal({
  close,
  demo,
}: {
  close: () => void;
  demo: boolean;
}) {
  const [groups, setGroups] = useState<WavePreference[]>([]),
    [error, setError] = useState(""),
    [loading, setLoading] = useState(true),
    [saving, setSaving] = useState(false);
  useEffect(() => {
    let cancelled = false;
    if (demo) {
      setError("Настройки из Яндекс Музыки появятся после входа.");
      setLoading(false);
      return;
    }
    void bridge
      .rpc<{ groups: WavePreference[] }>("waveSettings", {})
      .then((r) => {
        if (!cancelled) setGroups(r.groups);
      })
      .catch((e) => {
        if (!cancelled) setError(e.message);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [demo]);
  async function apply() {
    setSaving(true);
    setError("");
    try {
      await bridge.rpc("waveSettings", {
        settings: Object.fromEntries(groups.map((g) => [g.key, g.selected])),
      });
      close();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Не удалось настроить волну");
    } finally {
      setSaving(false);
    }
  }
  return (
    <Modal
      title="Настроить волну"
      subtitle="Твои настройки Яндекс Музыки"
      close={close}
      footer={
        <Button
          icon={Play}
          loading={saving}
          disabled={
            loading ||
            !groups.length ||
            groups.some((g) => !g.values.some((v) => v.value === g.selected))
          }
          onClick={() => void apply()}
        >
          Со следующего трека
        </Button>
      }
    >
      {loading && <p className="text-(--muted)">Загружаю настройки…</p>}
      {error && (
        <p role="alert" className="text-(--muted)">
          {error}
        </p>
      )}
      {groups.map((g) => (
        <div className="wave-preference" key={g.key}>
          <h3>{g.name}</h3>
          <div className="wave-preference-values">
            <FilterChips
              label={g.name}
              value={g.selected}
              options={g.values.map((v) => ({ value: v.value, label: v.name }))}
              onValueChange={(value) =>
                setGroups((old) =>
                  old.map((x) =>
                    x.key === g.key ? { ...x, selected: value } : x,
                  ),
                )
              }
            />
          </div>
        </div>
      ))}
    </Modal>
  );
}
function LoginModal({
  close,
  notice,
  act,
  state,
}: {
  close: () => void;
  notice: (message: string) => void;
  act: Act;
  state: State;
}) {
  const [busy, setBusy] = useState(false);
  const [auth, setAuth] = useState<{
    url: string;
    code: string;
    interval: number;
    expiresIn: number;
  } | null>(null);
  const [error, setError] = useState("");
  const [token, setToken] = useState("");
  const [advanced, setAdvanced] = useState(false);
  useEffect(() => {
    if (!auth) return;
    let cancelled = false;
    const deadline = Date.now() + auth.expiresIn * 1000;
    const poll = async () => {
      if (cancelled) return;
      if (Date.now() > deadline) {
        setError("Код истёк. Закрой окно и запроси новый.");
        return;
      }
      try {
        const response = await bridge.rpc<{ done: boolean }>("authPoll");
        if (response.done) {
          close();
          return;
        }
        if (!cancelled)
          timer = setTimeout(poll, Math.max(3, auth.interval) * 1000);
      } catch (e) {
        if (!cancelled) setError((e as Error).message);
      }
    };
    let timer = setTimeout(poll, Math.max(3, auth.interval) * 1000);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [auth]);
  return (
    <Modal
      title="Твоя музыка начинается здесь"
      subtitle="Войди в аккаунт Яндекса с подпиской Плюс."
      close={close}
    >
      <div className="login-intro">
        <div className="login-icon">
          <AudioLines size={32} />
        </div>
        <p>
          Библиотека и Станции твоего аккаунта.
          <br />
          Пароль вводится только на странице Яндекса.
        </p>
      </div>
      <Button
        icon={ArrowUpRight}
        className="w-full"
        loading={busy}
        onClick={async () => {
          setBusy(true);
          setError("");
          try {
            const result = await bridge.login();
            if (result) close();
          } catch (e) {
            setError((e as Error).message);
          } finally {
            setBusy(false);
          }
        }}
      >
        {state.hasStationSession
          ? "Обновить вход в Яндекс"
          : "Войти через Яндекс"}
      </Button>
      <div className="login-divider">
        <span>или подтвердить вход в браузере</span>
      </div>
      {!auth ? (
        <Button
          icon={Keyboard}
          variant="secondary"
          className="w-full"
          onClick={async () => {
            setBusy(true);
            try {
              setAuth(await bridge.rpc("authStart"));
            } catch (e) {
              setError((e as Error).message);
            } finally {
              setBusy(false);
            }
          }}
          disabled={busy}
        >
          Войти по коду устройства
        </Button>
      ) : (
        <div className="auth-code">
          <p>Открой страницу Яндекса и введи код</p>
          <div className="code-box">
            <strong>{auth.code}</strong>
            <IconButton
              icon={Copy}
              label="Скопировать код"
              onClick={() => {
                void bridge.copy(auth.code);
                notice("Код скопирован");
              }}
            />
          </div>
          <Button
            icon={ExternalLink}
            variant="tonal"
            onClick={() => void bridge.open(auth.url)}
          >
            Открыть Яндекс
          </Button>
          <small>
            <LoaderCircle size={14} className="animate-spin" /> Жду
            подтверждения входа
          </small>
        </div>
      )}
      {error && (
        <div className="error-note" role="alert">
          <AlertCircle size={18} />
          {error}
        </div>
      )}
      <button
        className="advanced-toggle"
        onClick={() => setAdvanced((x) => !x)}
      >
        {advanced ? "Скрыть" : "Другой способ входа"} <ChevronRight size={14} />
      </button>
      {advanced && (
        <form
          className="flex flex-col gap-3"
          onSubmit={async (e) => {
            e.preventDefault();
            const ok = await act("loginToken", { token });
            if (ok) close();
          }}
        >
          <label className="field-label">
            Токен Яндекс Музыки
            <input
              type="password"
              autoComplete="off"
              value={token}
              onChange={(e) => setToken(e.target.value)}
              placeholder="OAuth-токен"
            />
          </label>
          <Button
            icon={Check}
            variant="secondary"
            type="submit"
            disabled={!token.trim()}
          >
            Подключить библиотеку
          </Button>
        </form>
      )}
      <p className="privacy-note">
        Сессия хранится на этом компьютере в защищённом хранилище ОС. Лад
        обращается к Яндексу напрямую.
      </p>
    </Modal>
  );
}
function DeviceModal({
  state,
  act,
  close,
  login,
}: {
  state: State;
  act: Act;
  close: () => void;
  login: () => void;
}) {
  const [devices, setDevices] = useState(state.devices);
  const [busy, setBusy] = useState(false);
  const [host, setHost] = useState("");
  const [selected, setSelected] = useState(state.deviceId || "");
  const [selectedOutput, setSelectedOutput] = useState<State["output"]>(
    state.output,
  );
  const [error, setError] = useState("");
  const selectedDevice = devices.find((d) => d.id === selected);
  const ambiguous = deviceAmbiguous(selectedDevice, devices);
  const selectionKey = JSON.stringify([
    selectedOutput,
    selectedDevice?.id,
    selectedDevice?.name,
    selectedDevice?.room,
    selectedDevice?.household,
  ]);
  const [warningKey, setWarningKey] = useState("");
  const confirmAmbiguous = warningKey === selectionKey;
  const devicesKey = JSON.stringify(
    devices.map((d) => [d.id, d.name, d.room, d.household]),
  );
  useEffect(() => setWarningKey(""), [selectionKey, devicesKey]);
  useEffect(() => {
    if (state.devices.length || !state.demo) setDevices(state.devices);
  }, [state.devices, state.demo]);
  const refresh = async () => {
    setWarningKey("");
    setBusy(true);
    try {
      const items = await bridge.rpc<State["devices"]>("devices");
      setDevices(items);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  useEffect(() => {
    if (state.hasStationSession || state.demo) void refresh();
  }, []);
  const choose = async (id: string, allowAmbiguous = false) => {
    setBusy(true);
    setError("");
    try {
      const d = devices.find((item) => item.id === id);
      if (!d) throw Error("Обнови список Станций");
      await bridge.rpc("connect", {
        id,
        host: host || undefined,
        identity: {
          name: d.name,
          room: d.room || "",
          household: d.household || "",
        },
        ...(allowAmbiguous ? { allowAmbiguous: true } : {}),
      });
      await bridge.rpc("output", { output: "station", transfer: true });
      close();
    } catch (e) {
      setError((e as Error).message);
      setSelected(id);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal
      title="Где будем слушать?"
      className="device-dialog"
      subtitle="Одна очередь — компьютер или Яндекс Станция."
      close={close}
      footer={
        (devices.length > 0 || selectedOutput === "local") && (
          <div className="transfer-action">
            {ambiguous && confirmAmbiguous && (
              <>
                <div className="error-note" role="alert">
                  Точно на эту Станцию? У нескольких Станций совпадают имя и
                  комната. Лад не может определить, где включится звук. Выбрана:{" "}
                  {deviceLabel(selectedDevice)} · ID{" "}
                  {selectedDevice?.id.slice(-8)}.
                </div>
                <Button variant="secondary" onClick={() => setWarningKey("")}>
                  Назад к выбору
                </Button>
              </>
            )}
            {state.playback.track && (
              <p>
                «{state.playback.track.title}» продолжится с{" "}
                {duration(state.playback.position)}. Очередь сохранится.
              </p>
            )}
            <Button
              icon={selectedOutput === "station" ? Speaker : Monitor}
              className="w-full"
              loading={busy}
              disabled={selectedOutput === "station" && !selectedDevice}
              onClick={async () => {
                if (selectedOutput === "station") {
                  if (ambiguous && !confirmAmbiguous) {
                    setWarningKey(selectionKey);
                    return;
                  }
                  await choose(selected, ambiguous && confirmAmbiguous);
                } else {
                  const result = await act("output", {
                    output: "local",
                    transfer: true,
                  });
                  if (result) close();
                }
              }}
            >
              {selectedOutput === "station"
                ? ambiguous && confirmAmbiguous
                  ? "Всё равно включить"
                  : `Продолжить: ${deviceLabel(selectedDevice)}`
                : bridge.platform === "darwin"
                  ? "Слушать на Mac"
                  : "Слушать на компьютере"}
            </Button>
          </div>
        )
      }
    >
      {state.blockExplicit && (
        <div className="content-filter-note">
          <Check size={16} /> Фильтр 18+ включён в Ладе
        </div>
      )}
      <button
        className={clsx(
          "device-option",
          selectedOutput === "local" && "selected",
        )}
        onClick={() => setSelectedOutput("local")}
      >
        <span className="device-icon">
          <Monitor size={25} />
        </span>
        <div>
          <strong>
            {bridge.platform === "darwin" ? "Этот Mac" : "Этот компьютер"}
          </strong>
          <small>Системный аудиовыход</small>
        </div>
        {selectedOutput === "local" && <Check size={20} />}
      </button>
      <div className="device-group-title">
        <span>ЯНДЕКС СТАНЦИИ</span>
        <IconButton
          icon={RefreshCw}
          label="Обновить устройства"
          disabled={busy || (!state.hasStationSession && !state.demo)}
          onClick={() => void refresh()}
        />
      </div>
      {devices.map((d) => (
        <button
          className={clsx(
            "device-option",
            selectedOutput === "station" && selected === d.id && "selected",
          )}
          key={d.id}
          onClick={() => {
            setSelected(d.id);
            setSelectedOutput("station");
          }}
          disabled={busy}
        >
          <span className="device-icon">
            <Speaker size={25} />
          </span>
          <div>
            <strong>{deviceTitle(d)}</strong>
            <small>{deviceContext(d)}</small>
            {deviceAmbiguous(d, devices) && (
              <small>Нельзя различить устройства · ID {d.id.slice(-8)}</small>
            )}
            <small>
              {state.demo
                ? "Пример устройства"
                : d.host
                  ? `${d.host} · локальная сеть`
                  : "Не найдена в локальной сети"}
            </small>
          </div>
          {selectedOutput === "station" && selected === d.id ? (
            <Check size={20} />
          ) : (
            <ChevronRight size={20} />
          )}
        </button>
      ))}
      {ambiguous && !confirmAmbiguous && (
        <div className="error-note" role="alert">
          {confirmAmbiguous ? "Точно на эту Станцию? " : ""}У нескольких Станций
          совпадают имя и комната. Лад не может определить, где включится звук.
          Выбрана: {deviceLabel(selectedDevice)} · ID{" "}
          {selectedDevice?.id.slice(-8)}. Укажи разные имена или комнаты в «Доме
          с Алисой», чтобы различать их.
        </div>
      )}
      {!devices.length && !busy && (
        <Empty
          icon={Speaker}
          title={
            state.hasStationSession
              ? "Пока не вижу Станцию"
              : "Подключи свой аккаунт"
          }
          action={
            !state.hasStationSession ? (
              <Button icon={ArrowUpRight} variant="secondary" onClick={login}>
                Войти для Станции
              </Button>
            ) : undefined
          }
        >
          {state.hasStationSession
            ? "Убедись, что колонка привязана к этому аккаунту и подключена к той же локальной сети."
            : "Для поиска колонки нужен вход в аккаунт её владельца."}
        </Empty>
      )}
      {busy && (
        <p className="loading-note">
          <LoaderCircle size={17} className="animate-spin" /> Подключаюсь к
          устройству…
        </p>
      )}
      {error && (
        <div className="error-note">
          <AlertCircle size={17} />
          {error}
        </div>
      )}
      {(selected || state.hasStationSession) && !state.demo && (
        <details className="manual-host">
          <summary>Указать IP Станции вручную</summary>
          <p>
            Если автоматический поиск не сработал. Адрес можно посмотреть в
            роутере.
          </p>
          <div className="flex gap-2">
            <input
              value={host}
              onChange={(e) => setHost(e.target.value)}
              placeholder="192.168.1.25"
              aria-label="IP Станции"
            />
            <Button
              variant="secondary"
              disabled={!host || !selected || busy}
              onClick={() => void choose(selected)}
            >
              Подключить
            </Button>
          </div>
        </details>
      )}
      <div className="inline-note mt-4">
        <Wifi size={17} />
        <span>
          Станция и компьютер должны находиться в одной локальной сети.
          Bluetooth не используется.
        </span>
      </div>
    </Modal>
  );
}
function LinkModal({
  close,
  act,
  onResult,
}: {
  close: () => void;
  act: Act;
  onResult: (data: Collection) => void;
}) {
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  return (
    <Modal
      title="Открыть музыку по ссылке"
      subtitle="Трек, альбом или плейлист Яндекс Музыки."
      close={close}
    >
      <form
        className="link-form flex flex-col gap-4"
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          const data = await act<Collection>("link", { url: value });
          setBusy(false);
          if (data) onResult(data);
        }}
      >
        <TextField
          label="Ссылка Яндекс Музыки"
          value={value}
          onChange={(e) => setValue(e.target.value)}
          placeholder="https://music.yandex.ru/…"
          aria-label="Ссылка Яндекс Музыки"
        />
        <Button
          icon={ArrowRight}
          type="submit"
          disabled={!value.trim()}
          loading={busy}
        >
          Открыть
        </Button>
      </form>
    </Modal>
  );
}
function SettingsPage({
  state,
  act,
  theme,
  onTheme,
  onLogin,
  onDevices,
  onDownloads,
  onAudio,
  onLogout,
}: {
  state: State;
  act: Act;
  theme: Theme;
  onTheme: (theme: Theme) => void;
  onLogin: () => void;
  onDevices: () => void;
  onDownloads: () => void;
  onAudio: () => void;
  onLogout: () => void;
}) {
  const update = (value: Partial<Theme>) => onTheme({ ...theme, ...value });
  const [filterBusy, setFilterBusy] = useState(false);
  return (
    <div className="settings-page">
      <div className="page-heading">
        <span className="eyebrow">ТВОЁ ПРОСТРАНСТВО</span>
        <h1>Настройки</h1>
      </div>
      <DownloadSettings onOpen={onDownloads} />
      <section className="settings-section">
        <h2>Аккаунт и устройства</h2>
        <div className="setting-row">
          <div>
            <strong>{state.profile?.name || "Яндекс Музыка"}</strong>
            <p>
              {state.demo
                ? "Режим знакомства · музыка не воспроизводится"
                : state.hasMusicSession
                  ? "Музыкальная библиотека подключена"
                  : "Войди, чтобы открыть свою музыку"}
            </p>
          </div>
          <Button icon={ArrowUpRight} variant="secondary" onClick={onLogin}>
            {state.hasMusicSession ? "Обновить вход" : "Войти"}
          </Button>
        </div>
        <div className="setting-row">
          <div>
            <strong>Устройство воспроизведения</strong>
            <p>
              {state.output === "local"
                ? "Системный аудиовыход компьютера"
                : deviceLabel(
                    state.devices.find((d) => d.id === state.deviceId),
                  )}
            </p>
          </div>
          <Button icon={Speaker} variant="secondary" onClick={onDevices}>
            Выбрать
          </Button>
        </div>
        <div className="setting-row">
          <div>
            <strong>Синхронизировать громкость с устройством</strong>
            <p>
              Системный регулятор управляет Ладом, в том числе на Станции.
              Выключено по умолчанию.
            </p>
          </div>
          <OrbitSwitch
            label="Синхронизировать громкость с устройством"
            className="lad-toggle"
            checked={!!state.syncVolume}
            onChange={() =>
              void act("setVolumeSync", { enabled: !state.syncVolume })
            }
          />
        </div>
        <div className="setting-row">
          <div>
            <strong>Профиль звука</strong>
            <p>
              Пресеты, 10-полосный эквалайзер, dB-предусиление и защита пиков
              для каждого выхода.
            </p>
          </div>
          <Button
            icon={SlidersHorizontal}
            variant="secondary"
            onClick={onAudio}
          >
            Настроить
          </Button>
        </div>
      </section>
      <section className="settings-section">
        <div className="section-title">
          <h2>Контент</h2>
        </div>
        <div className="setting-row">
          <div>
            <strong>Не воспроизводить 18+</strong>
            <p>
              Пропускать треки с маркировкой Яндекса. Настройка действует только
              в Ладе.
            </p>
          </div>
          <OrbitSwitch
            label="Не воспроизводить 18+"
            className="lad-toggle"
            checked={state.blockExplicit}
            disabled={filterBusy}
            onChange={async () => {
              setFilterBusy(true);
              await act("setContentFilter", { enabled: !state.blockExplicit });
              setFilterBusy(false);
            }}
          />
        </div>
        <p className="settings-content-note">
          Фильтр действует на музыку, запускаемую из Лада. Голосовые команды
          Станции и другие приложения он не меняет.
        </p>
      </section>
      <section className="settings-section">
        <div className="section-title">
          <h2>Оформление</h2>
          <span className="subtle-label">Orbit UI · 0.2.0</span>
        </div>
        <div className="setting-row">
          <div>
            <strong>Размер интерфейса</strong>
            <p>Текст, иконки, кнопки и отступы меняются вместе.</p>
          </div>
          <div className="interface-scale-control">
            <button
              className="scale-step"
              aria-label="Уменьшить интерфейс"
              disabled={theme.scale <= MIN_INTERFACE_SCALE}
              onClick={() =>
                update({ scale: stepInterfaceScale(theme.scale, -5) })
              }
            >
              −
            </button>
            <SelectField
              label="Масштаб"
              aria-label="Размер интерфейса"
              value={String(theme.scale)}
              onChange={(event) =>
                update({ scale: Number(event.target.value) })
              }
              options={interfaceScaleOptions(theme.scale).map((scale) => ({
                value: String(scale),
                label: `${Math.round(scale)}%`,
              }))}
            />
            <button
              className="scale-step"
              aria-label="Увеличить интерфейс"
              disabled={theme.scale >= MAX_INTERFACE_SCALE}
              onClick={() =>
                update({ scale: stepInterfaceScale(theme.scale, 5) })
              }
            >
              +
            </button>
          </div>
        </div>
        <div className="setting-row">
          <div>
            <strong>Основа</strong>
            <p>Геометрия и шрифт остаются в стиле Лад.</p>
          </div>
          <Segmented
            label="Основа"
            options={[
              { value: "dark", label: "Dark" },
              { value: "oled", label: "OLED" },
            ]}
            value={theme.base}
            onValueChange={(base) => update({ base: base as Theme["base"] })}
          />
        </div>
        <div className="setting-row">
          <div>
            <strong>Окраска</strong>
            <p>
              Исходная палитра, цветной акцент или лёгкий оттенок поверхностей.
            </p>
          </div>
          <SelectField
            label="Палитра"
            aria-label="Окраска интерфейса"
            value={theme.mode}
            onChange={(event) =>
              update({ mode: event.target.value as Theme["mode"] })
            }
            options={[
              { value: "default", label: "Исходная" },
              { value: "accent", label: "Акцентная" },
              { value: "tinted", label: "Тонированная" },
            ]}
          />
        </div>
        {theme.mode !== "default" && (
          <div className="setting-row">
            <div>
              <strong>Цвет акцента</strong>
              <p>Смысловые цвета ошибок и статусов остаются независимыми.</p>
            </div>
            <AccentColorPicker
              value={theme.seed}
              onChange={(seed) => update({ seed })}
            />
          </div>
        )}
        <div className="setting-row">
          <div>
            <strong>Прозрачность</strong>
            <p>Стекло на плавающих элементах управления.</p>
          </div>
          <OrbitSwitch
            label="Прозрачность"
            className="lad-toggle"
            checked={theme.transparency}
            onChange={() => update({ transparency: !theme.transparency })}
          />
        </div>
        <Button
          variant="ghost"
          icon={RefreshCw}
          onClick={() => onTheme(defaultTheme)}
        >
          Сбросить оформление
        </Button>
      </section>
      <section className="settings-section">
        <h2>Текст и воспроизведение</h2>
        <div className="setting-row">
          <div>
            <strong>Яркость волны</strong>
            <p>Свет точек и связей вокруг обложки.</p>
          </div>
          <div className="flex items-center gap-3">
            <input
              type="range"
              min="0"
              max="100"
              step="5"
              value={theme.waveIntensity}
              aria-label="Яркость волны"
              onChange={(e) =>
                update({ waveIntensity: Number(e.target.value) })
              }
            />
            <span>{theme.waveIntensity}%</span>
          </div>
        </div>
        <div className="setting-row">
          <div>
            <strong>Режим волны</strong>
            <p>
              {theme.waveQuality === "eco"
                ? "20 FPS для минимальной нагрузки."
                : theme.waveQuality === "smooth"
                  ? "До 60 FPS с приоритетом плавности."
                  : "До 60 FPS, меньше при высокой нагрузке."}{" "}
              Экономия энергии и перегрев всегда в приоритете.
            </p>
          </div>
          <Segmented
            label="Режим волны"
            options={[
              { value: "auto", label: "Авто" },
              { value: "eco", label: "Экономный" },
              { value: "smooth", label: "Плавный" },
            ]}
            value={theme.waveQuality}
            onValueChange={(waveQuality) =>
              update({ waveQuality: waveQuality as Theme["waveQuality"] })
            }
          />
        </div>
        <div className="setting-row">
          <div>
            <strong>Плавность движения</strong>
            <p>
              Меньше — резкая реакция на музыку. Больше — мягкие и спокойные
              движения.
            </p>
          </div>
          <div className="flex items-center gap-3">
            <input
              type="range"
              min="0"
              max="100"
              step="5"
              value={theme.waveSmoothing}
              aria-label="Плавность движения"
              onChange={(e) =>
                update({ waveSmoothing: Number(e.target.value) })
              }
            />
            <span>{theme.waveSmoothing}%</span>
          </div>
        </div>
        <div className="setting-row">
          <div>
            <strong>Поправка синхронизации текста</strong>
            <p>
              Для задержки конкретной колонки. Только для текста с временными
              метками.
            </p>
          </div>
          <div className="flex items-center gap-3">
            <input
              className="w-28"
              type="range"
              min="-5"
              max="5"
              step="0.1"
              value={theme.lyricOffset}
              aria-label="Поправка синхронизации текста"
              onChange={(e) => update({ lyricOffset: Number(e.target.value) })}
            />
            <span className="w-16 text-right tabular-nums">
              {theme.lyricOffset > 0 ? "+" : ""}
              {theme.lyricOffset.toFixed(1)} с
            </span>
          </div>
        </div>
        <div className="setting-row">
          <div>
            <strong>Качество на компьютере</strong>
            <p>
              Лучший доступный MP3-поток, до 320 кбит/с. Доступность зависит от
              записи и подписки.
            </p>
          </div>
          <span className="subtle-label">Автоматически</span>
        </div>
        <div className="inline-note">
          <Info size={18} />
          <span>
            Очередью, собранной в Лад, управляет приложение. Для автоматического
            перехода между треками на Станции Лад должен работать. Закрытие окна
            во время музыки скрывает приложение. Полный выход доступен через системное меню.
          </span>
        </div>
      </section>
      <section className="settings-section">
        <h2>Клавиши</h2>
        <div className="shortcut-grid">
          {[
            ["Поиск", "Ctrl K"],
            ["Пауза / продолжить", "Пробел"],
            ["Следующий трек", "Ctrl →"],
            ["Предыдущий трек", "Ctrl ←"],
            ["Текст песни", "Ctrl L"],
          ].map(([name, key]) => (
            <div key={name}>
              <span>{name}</span>
              <kbd>{key}</kbd>
            </div>
          ))}
        </div>
      </section>
      <UpdateSection />
      <section className="settings-section">
        <h2>О Ладе</h2>
        <p className="settings-about">
          Независимый клиент. Не связан с Яндексом. Каталог, подписка, музыка и
          тексты предоставляются сервисом Яндекс Музыка. Подключение к Станции
          использует неофициальный локальный протокол Glagol.
        </p>
        <p className="settings-about">
          Внутри: React, Electron, yandex-music (LGPL-3.0), aiohttp, zeroconf,
          Golos Text (OFL). Исходники клиента и лицензии поставляются со
          сборкой.
        </p>
        {state.profile && (
          <Button icon={LogOut} variant="danger" onClick={onLogout}>
            {state.demo ? "Выйти из демо" : "Выйти из аккаунта"}
          </Button>
        )}
      </section>
      <InterfaceDesignSetting />
    </div>
  );
}
