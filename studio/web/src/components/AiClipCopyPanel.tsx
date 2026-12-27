import React, { useEffect, useRef, useState } from "react";
import { Check, Copy, Loader2, Sparkles } from "lucide-react";
import { api } from "../api";
import type { AiClipCopy } from "../types";

interface Props {
  aiEnabled: boolean;
  transcript: string;
  onPickHook: (hook: string) => void;
}

async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      document.body.removeChild(ta);
      return true;
    } catch {
      return false;
    }
  }
}

export const AiClipCopyPanel: React.FC<Props> = ({ aiEnabled, transcript, onPickHook }) => {
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState<AiClipCopy | null>(null);
  const [err, setErr] = useState("");
  const [copied, setCopied] = useState<string | null>(null);
  const copyTimerRef = useRef<number | null>(null);
  useEffect(() => () => {
    if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current);
  }, []);

  if (!aiEnabled) return null;

  const run = async () => {
    setOpen(true);
    if (loading) return;
    setErr("");
    if (result) return;
    if (transcript.trim().length < 20) {
      setErr("В клипе слишком мало распознанного текста");
      return;
    }
    setLoading(true);
    try {
      setResult(await api.aiClipCopy({ transcript }));
    } catch (exc) {
      setErr(exc instanceof Error ? exc.message : "Не удалось сгенерировать хуки");
    } finally {
      setLoading(false);
    }
  };

  const doCopy = async (key: string, value: string) => {
    if (await copyText(value)) {
      setCopied(key);
      if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current);
      copyTimerRef.current = window.setTimeout(() => {
        setCopied(null);
        copyTimerRef.current = null;
      }, 1800);
    }
  };

  return (
    <div className="rounded-xl border border-line bg-bg0 p-3 space-y-2.5">
      <div className="flex items-center justify-between gap-2">
        <div className="text-[13px] font-medium text-text">ИИ: хуки и заголовок</div>
        <button
          type="button"
          onClick={() => (open ? setOpen(false) : void run())}
          className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-accent/10 hover:bg-accent/15 border border-accent/40 text-[12.5px] font-medium text-accent-strong transition-colors"
        >
          <Sparkles className="w-3.5 h-3.5" />
          {open ? "Скрыть" : "Сгенерировать"}
        </button>
      </div>

      {open && (
        <>
          {loading && (
            <div className="flex items-center gap-2 text-[13px] text-text2">
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
              Придумываю хуки и заголовок…
            </div>
          )}

          {result && (
            <div className="space-y-2.5">
              {result.hooks.length > 0 && (
                <div className="space-y-1.5">
                  <div className="text-[12.5px] text-text2">Хуки (нажмите, чтобы подставить)</div>
                  {result.hooks.map((hook, i) => (
                    <button
                      key={`${i}-${hook}`}
                      type="button"
                      onClick={() => onPickHook(hook)}
                      className="w-full text-left px-2.5 py-2 rounded-lg bg-bg1 hover:bg-card border border-line text-[13px] text-text transition-colors"
                    >
                      {hook}
                    </button>
                  ))}
                </div>
              )}

              {result.title && (
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="text-[12.5px] text-text2">Заголовок</div>
                    <div className="text-[13px] text-text leading-relaxed">{result.title}</div>
                  </div>
                  <button
                    type="button"
                    onClick={() => void doCopy("title", result.title)}
                    className="shrink-0 p-1.5 rounded-md text-text2 hover:text-text hover:bg-raised transition-colors"
                    title="Скопировать заголовок"
                    aria-label="Скопировать заголовок"
                  >
                    {copied === "title" ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
                  </button>
                </div>
              )}

              {result.description && (
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="text-[12.5px] text-text2">Описание</div>
                    <div className="text-[13px] text-text2 leading-relaxed whitespace-pre-line">
                      {result.description}
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() => void doCopy("description", result.description)}
                    className="shrink-0 p-1.5 rounded-md text-text2 hover:text-text hover:bg-raised transition-colors"
                    title="Скопировать описание"
                    aria-label="Скопировать описание"
                  >
                    {copied === "description" ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
                  </button>
                </div>
              )}

              {result.hashtags.length > 0 && (
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="text-[12.5px] text-text2">Хэштеги</div>
                    <div className="text-[13px] text-text2 leading-relaxed">
                      {result.hashtags.map((h) => (h.startsWith("#") ? h : `#${h}`)).join(" ")}
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() =>
                      void doCopy(
                        "hashtags",
                        result.hashtags.map((h) => (h.startsWith("#") ? h : `#${h}`)).join(" ")
                      )
                    }
                    className="shrink-0 p-1.5 rounded-md text-text2 hover:text-text hover:bg-raised transition-colors"
                    title="Скопировать хэштеги"
                    aria-label="Скопировать хэштеги"
                  >
                    {copied === "hashtags" ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
                  </button>
                </div>
              )}
            </div>
          )}

          {err && <div className="text-[12.5px] text-danger leading-relaxed">{err}</div>}
          {result && (
            <div className="text-[12.5px] text-text2 tabular-nums">
              Осталось {result.remaining} из {result.limit || 12} запросов в час
            </div>
          )}
        </>
      )}
    </div>
  );
};
