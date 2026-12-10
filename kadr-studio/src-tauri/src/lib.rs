use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};
use tauri::{AppHandle, Emitter, Manager, RunEvent, WindowEvent};
use uuid::Uuid;

mod process;
mod segments;
mod tools;

struct AppState {
    data_dir: PathBuf,
    tools_dir: PathBuf,
    media_tools_config: PathBuf,
    media_tools_dir: Mutex<Option<PathBuf>>,
    write_lock: Mutex<()>,
    ffmpeg_installing: AtomicBool,
}

struct InstallFlagGuard<'a>(&'a AtomicBool);

impl Drop for InstallFlagGuard<'_> {
    fn drop(&mut self) {
        self.0.store(false, Ordering::SeqCst);
    }
}

#[derive(Clone, Serialize)]
#[serde(rename_all = "camelCase")]
struct DownloadProgress {
    downloaded: u64,
    total: u64,
}

#[derive(Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
struct Project {
    id: String,
    title: String,
    source: String,
    duration: f64,
    #[serde(default)]
    audio_tracks: Vec<AudioTrack>,
    #[serde(default)]
    default_audio_track: Option<u32>,
    created_at: DateTime<Utc>,
    clips: Vec<Clip>,
}

#[derive(Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
struct AudioTrack {
    audio_index: u32,
    stream_index: u32,
    language: String,
    title: String,
    codec: String,
    channels: u32,
    is_russian: bool,
    label: String,
}

#[derive(Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
struct Clip {
    id: String,
    path: String,
    start: f64,
    end: f64,
    created_at: DateTime<Utc>,
}

#[derive(Deserialize)]
struct ProbeResult {
    format: ProbeFormat,
    #[serde(default)]
    streams: Vec<ProbeStream>,
}

#[derive(Deserialize)]
struct ProbeStream {
    index: Option<u32>,
    codec_type: Option<String>,
    codec_name: Option<String>,
    channels: Option<u32>,
    tags: Option<HashMap<String, String>>,
}

fn is_russian_audio(language: &str, title: &str) -> bool {
    let language = language.to_lowercase();
    let title = title.to_lowercase();
    ["ru", "rus", "russian", "рус"]
        .iter()
        .any(|value| language == *value)
        || title.contains("рус")
        || title.contains("russian")
        || title.contains("дубляж")
}

fn preferred_audio_track(tracks: &[AudioTrack]) -> Option<u32> {
    tracks
        .iter()
        .find(|track| track.is_russian)
        .or_else(|| tracks.first())
        .map(|track| track.audio_index)
}

fn parse_probe_result(probe: ProbeResult) -> Result<(f64, Vec<AudioTrack>, Option<u32>), String> {
    let duration = probe
        .format
        .duration
        .parse::<f64>()
        .map_err(|error| format!("Некорректная длительность видео: {error}"))?;
    let mut tracks = Vec::new();
    for stream in probe
        .streams
        .into_iter()
        .filter(|stream| stream.codec_type.as_deref() == Some("audio"))
    {
        let tags = stream.tags.unwrap_or_default();
        let tag = |name: &str| {
            tags.iter()
                .find(|(key, _)| key.eq_ignore_ascii_case(name))
                .map(|(_, value)| value.trim().to_string())
                .unwrap_or_default()
        };
        let language = tag("language");
        let title = tag("title");
        let codec = stream.codec_name.unwrap_or_default().to_lowercase();
        let channels = stream.channels.unwrap_or_default();
        let is_russian = is_russian_audio(&language, &title);
        let audio_index = tracks.len() as u32;
        let mut label = format!("Дорожка {}", audio_index + 1);
        if !language.is_empty() {
            label.push_str(&format!(" · {}", language.to_uppercase()));
        }
        if !title.is_empty() {
            label.push_str(&format!(" · {title}"));
        }
        if !codec.is_empty() || channels > 0 {
            label.push_str(&format!(
                " ({})",
                [
                    codec.clone(),
                    if channels > 0 {
                        format!("{channels}ch")
                    } else {
                        String::new()
                    }
                ]
                .into_iter()
                .filter(|value| !value.is_empty())
                .collect::<Vec<_>>()
                .join(", ")
            ));
        }
        tracks.push(AudioTrack {
            audio_index,
            stream_index: stream.index.unwrap_or(audio_index),
            language,
            title,
            codec,
            channels,
            is_russian,
            label,
        });
    }
    let default_audio_track = preferred_audio_track(&tracks);
    Ok((duration, tracks, default_audio_track))
}

#[derive(Deserialize)]
struct ProbeFormat {
    duration: String,
}

fn binary_path(name: &str, media_tools_dir: Option<&Path>) -> Option<PathBuf> {
    let exe = if cfg!(windows) {
        format!("{name}.exe")
    } else {
        name.to_string()
    };
    if let Some(directory) = media_tools_dir {
        let candidate = directory.join(&exe);
        if candidate.is_file() {
            return Some(candidate);
        }
    }
    if let Some(path) = std::env::var_os("PATH") {
        for dir in std::env::split_paths(&path) {
            let candidate = dir.join(&exe);
            if candidate.is_file() {
                return Some(candidate);
            }
        }
    }
    let local = std::env::var_os("LOCALAPPDATA").map(PathBuf::from);
    let exe_dir = std::env::current_exe()
        .ok()
        .and_then(|path| path.parent().map(Path::to_path_buf));
    let work_dir = std::env::current_dir().ok();
    let candidates = [
        local
            .as_ref()
            .map(|path| path.join("boCut").join("bin").join(&exe)),
        local
            .as_ref()
            .map(|path| path.join("studio.kadr.desktop").join("bin").join(&exe)),
        local
            .as_ref()
            .map(|path| path.join("studio.kadr.desktop").join("tools").join(&exe)),
        local.map(|path| path.join("KADR Studio").join("tools").join(&exe)),
        exe_dir.as_ref().map(|path| path.join("bin").join(&exe)),
        exe_dir.as_ref().map(|path| path.join("tools").join(&exe)),
        work_dir.as_ref().map(|path| path.join("bin").join(&exe)),
        work_dir.as_ref().map(|path| path.join("tools").join(&exe)),
        work_dir.and_then(|path| path.parent().map(|parent| parent.join("tools").join(&exe))),
    ];
    candidates.into_iter().flatten().find(|path| path.is_file())
}

fn read_projects(state: &AppState) -> Result<Vec<Project>, String> {
    let path = state.data_dir.join("projects.json");
    if !path.exists() {
        return Ok(Vec::new());
    }
    let bytes =
        fs::read(&path).map_err(|error| format!("Не удалось прочитать проекты: {error}"))?;
    serde_json::from_slice(&bytes).map_err(|error| format!("Файл проектов повреждён: {error}"))
}

fn lock_projects(state: &AppState) -> Result<MutexGuard<'_, ()>, String> {
    state
        .write_lock
        .lock()
        .map_err(|_| "Хранилище проектов заблокировано".to_string())
}

fn recover_project_store(data_dir: &Path) -> Result<(), String> {
    let destination = data_dir.join("projects.json");
    let temporary = data_dir.join("projects.json.tmp");
    let backup = data_dir.join("projects.json.bak");
    if !destination.exists() {
        if temporary.exists() {
            fs::rename(&temporary, &destination)
                .map_err(|error| format!("Не удалось восстановить хранилище проектов: {error}"))?;
        } else if backup.exists() {
            fs::rename(&backup, &destination).map_err(|error| {
                format!("Не удалось восстановить резервную копию проектов: {error}")
            })?;
        }
    } else if temporary.exists() {
        fs::remove_file(&temporary)
            .map_err(|error| format!("Не удалось удалить временный файл проектов: {error}"))?;
    }
    if destination.exists() && backup.exists() {
        fs::remove_file(&backup)
            .map_err(|error| format!("Не удалось удалить резервную копию проектов: {error}"))?;
    }
    Ok(())
}

fn save_projects(state: &AppState, projects: &[Project]) -> Result<(), String> {
    let destination = state.data_dir.join("projects.json");
    let temporary = state.data_dir.join("projects.json.tmp");
    let backup = state.data_dir.join("projects.json.bak");
    let bytes = serde_json::to_vec_pretty(projects).map_err(|error| error.to_string())?;
    if temporary.exists() {
        fs::remove_file(&temporary)
            .map_err(|error| format!("Не удалось очистить временный файл проектов: {error}"))?;
    }
    fs::write(&temporary, bytes)
        .map_err(|error| format!("Не удалось сохранить проекты: {error}"))?;
    if destination.exists() {
        if backup.exists() {
            fs::remove_file(&backup).map_err(|error| {
                format!("Не удалось очистить резервную копию проектов: {error}")
            })?;
        }
        fs::rename(&destination, &backup)
            .map_err(|error| format!("Не удалось подготовить обновление хранилища: {error}"))?;
    }
    if let Err(error) = fs::rename(&temporary, &destination) {
        if backup.exists() {
            let _ = fs::rename(&backup, &destination);
        }
        return Err(format!("Не удалось завершить сохранение: {error}"));
    }
    if backup.exists() {
        fs::remove_file(&backup)
            .map_err(|error| format!("Не удалось удалить резервную копию проектов: {error}"))?;
    }
    Ok(())
}

fn probe_media(
    source: &Path,
    state: &AppState,
) -> Result<(f64, Vec<AudioTrack>, Option<u32>), String> {
    let media_tools_dir = state
        .media_tools_dir
        .lock()
        .map_err(|_| "Настройки FFmpeg заблокированы".to_string())?;
    let ffprobe = binary_path("ffprobe", media_tools_dir.as_deref())
        .ok_or_else(|| "Укажите папку FFmpeg в настройках или установите FFmpeg.".to_string())?;
    probe_media_with(&ffprobe, source)
}

fn probe_media_with(
    ffprobe: &Path,
    source: &Path,
) -> Result<(f64, Vec<AudioTrack>, Option<u32>), String> {
    let mut command = process::hidden_command(ffprobe);
    command
        .args([
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=index,codec_type,codec_name,channels:stream_tags=language,title",
            "-of",
            "json",
        ])
        .arg(source);
    let result = process::run_tracked_output(command, "Не удалось запустить ffprobe")?;
    if !result.status.success() {
        return Err(String::from_utf8_lossy(&result.stderr).trim().to_string());
    }
    let probe: ProbeResult = serde_json::from_slice(&result.stdout)
        .map_err(|error| format!("Не удалось прочитать метаданные видео: {error}"))?;
    parse_probe_result(probe)
}

#[tauri::command]
fn list_projects(state: tauri::State<'_, Arc<AppState>>) -> Result<Vec<Project>, String> {
    let _guard = lock_projects(&state)?;
    read_projects(&state)
}

#[tauri::command]
async fn create_project(
    title: String,
    source: String,
    app: AppHandle,
    state: tauri::State<'_, Arc<AppState>>,
) -> Result<Project, String> {
    let state = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let source_path = PathBuf::from(source.trim())
            .canonicalize()
            .map_err(|error| format!("Не удалось открыть видео: {error}"))?;
        if !source_path.is_file() {
            return Err("Выбранный путь не является файлом".to_string());
        }
        app.asset_protocol_scope()
            .allow_file(&source_path)
            .map_err(|error| format!("Не удалось разрешить предпросмотр исходника: {error}"))?;
        let (duration, audio_tracks, default_audio_track) = probe_media(&source_path, &state)?;
        let _guard = lock_projects(&state)?;
        let mut projects = read_projects(&state)?;
        let project = Project {
            id: Uuid::new_v4().to_string(),
            title: if title.trim().is_empty() {
                source_path
                    .file_stem()
                    .and_then(|value| value.to_str())
                    .unwrap_or("Новый проект")
                    .to_string()
            } else {
                title.trim().to_string()
            },
            source: source_path.to_string_lossy().to_string(),
            duration,
            audio_tracks,
            default_audio_track,
            created_at: Utc::now(),
            clips: Vec::new(),
        };
        projects.insert(0, project.clone());
        save_projects(&state, &projects)?;
        Ok(project)
    })
    .await
    .map_err(|error| format!("Импорт видео прерван: {error}"))?
}

fn resolve_project_clips_dir(data_dir: &Path, project_id: &str) -> Result<PathBuf, String> {
    let trimmed = project_id.trim();
    if Uuid::parse_str(trimmed).is_err() {
        return Err("Некорректный идентификатор проекта".to_string());
    }
    let clips_root = data_dir.join("clips");
    let candidate = clips_root.join(trimmed);
    if !candidate.starts_with(&clips_root) {
        return Err("Небезопасный путь папки клипов проекта".to_string());
    }
    Ok(candidate)
}

#[tauri::command]
fn delete_project(project_id: String, state: tauri::State<'_, Arc<AppState>>) -> Result<(), String> {
    let clips_dir = resolve_project_clips_dir(&state.data_dir, &project_id).ok();
    let _guard = lock_projects(&state)?;
    let mut projects = read_projects(&state)?;
    let before = projects.len();
    projects.retain(|project| project.id != project_id);
    if projects.len() == before {
        return Err("Проект не найден".to_string());
    }
    let pending_dir = clips_dir.as_ref().and_then(|dir| {
        if dir.is_dir() {
            Some(dir.with_file_name(format!("{}.pending-delete", project_id.trim())))
        } else {
            None
        }
    });
    if let (Some(dir), Some(pending)) = (&clips_dir, &pending_dir) {
        if pending.exists() {
            let _ = fs::remove_dir_all(pending);
        }
        fs::rename(dir, pending)
            .map_err(|error| format!("Не удалось подготовить удаление папки клипов: {error}"))?;
    }
    if let Err(error) = save_projects(&state, &projects) {
        if let (Some(dir), Some(pending)) = (&clips_dir, &pending_dir) {
            if pending.exists() {
                let _ = fs::rename(pending, dir);
            }
        }
        return Err(error);
    }
    if let Some(pending) = pending_dir {
        if pending.exists() {
            fs::remove_dir_all(&pending)
                .map_err(|error| format!("Проект удалён, но папка клипов не очищена: {error}"))?;
        }
    }
    Ok(())
}

#[tauri::command]
fn delete_clip(
    project_id: String,
    clip_id: String,
    state: tauri::State<'_, Arc<AppState>>,
) -> Result<(), String> {
    let _guard = lock_projects(&state)?;
    let mut projects = read_projects(&state)?;
    let project = projects
        .iter_mut()
        .find(|project| project.id == project_id)
        .ok_or_else(|| "Проект не найден".to_string())?;
    let index = project
        .clips
        .iter()
        .position(|clip| clip.id == clip_id)
        .ok_or_else(|| "Клип не найден".to_string())?;
    let expected_path = state
        .data_dir
        .join("clips")
        .join(&project_id)
        .join(format!("{clip_id}.mp4"));
    if Path::new(&project.clips[index].path) != expected_path {
        return Err("Путь клипа не совпадает с хранилищем KADR Studio".to_string());
    }
    let pending_path = expected_path.with_extension("mp4.pending-delete");
    if pending_path.exists() {
        return Err("Клип уже помечен на удаление".to_string());
    }
    if expected_path.exists() {
        fs::rename(&expected_path, &pending_path)
            .map_err(|error| format!("Не удалось подготовить удаление клипа: {error}"))?;
    }
    project.clips.remove(index);
    if let Err(error) = save_projects(&state, &projects) {
        if pending_path.exists() {
            let _ = fs::rename(&pending_path, &expected_path);
        }
        return Err(error);
    }
    if pending_path.exists() {
        fs::remove_file(&pending_path)
            .map_err(|error| format!("Клип удалён из библиотеки, но файл не очищен: {error}"))?;
    }
    Ok(())
}

#[tauri::command]
async fn plan_segments(
    project_id: String,
    mode: String,
    target_len: f64,
    timecodes: Option<String>,
    state: tauri::State<'_, Arc<AppState>>,
) -> Result<Vec<segments::Segment>, String> {
    let state = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let project = {
            let _guard = lock_projects(&state)?;
            read_projects(&state)?
                .into_iter()
                .find(|project| project.id == project_id)
                .ok_or_else(|| "Проект не найден".to_string())?
        };
        let mut planned = match mode.as_str() {
            "equal" => segments::equal_segments(project.duration, target_len)?,
            "pauses" => {
                let media_tools_dir = state
                    .media_tools_dir
                    .lock()
                    .map_err(|_| "Настройки FFmpeg заблокированы".to_string())?;
                let ffmpeg = binary_path("ffmpeg", media_tools_dir.as_deref()).ok_or_else(|| {
                    "Укажите папку FFmpeg в настройках или установите FFmpeg.".to_string()
                })?;
                drop(media_tools_dir);
                segments::loudness_segments(
                    &ffmpeg,
                    Path::new(&project.source),
                    project.duration,
                    target_len,
                )?
            }
            "timecodes" => segments::parse_timecodes(timecodes.as_deref().unwrap_or_default())?,
            _ => return Err("Неизвестный способ разметки отрезков".to_string()),
        };
        if planned.len() > 200 {
            return Err(
                "План содержит больше 200 клипов. Увеличьте целевую длину и попробуйте снова."
                    .to_string(),
            );
        }
        for segment in &mut planned {
            if !segment.start.is_finite()
                || !segment.end.is_finite()
                || segment.start < 0.0
                || segment.end <= segment.start
                || segment.start >= project.duration
                || segment.end > project.duration + 0.5
            {
                return Err(format!(
                    "Отрезок {}–{} выходит за пределы исходного видео",
                    segment.start, segment.end
                ));
            }
            segment.end = segment.end.min(project.duration);
        }
        Ok(planned)
    })
    .await
    .map_err(|error| format!("Разметка отрезков прервана: {error}"))?
}

fn render_video(
    ffmpeg: &Path,
    source: &Path,
    output_path: &Path,
    start: f64,
    end: f64,
    audio_index: Option<u32>,
    crop_mode: &str,
) -> Result<(), String> {
    let video_filter = match crop_mode {
        "center" => "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1".to_string(),
        "fit" => "scale=1080:1920:force_original_aspect_ratio=decrease:force_divisible_by=2,pad=1080:1920:(ow-iw)/2:(oh-ih)/2:color=0x101412,setsar=1".to_string(),
        "blur" => String::new(),
        _ => return Err("Неизвестный режим кадрирования".to_string()),
    };
    let mut command = process::hidden_command(ffmpeg);
    command
        .args(["-hide_banner", "-loglevel", "error", "-y", "-ss"])
        .arg(format!("{start:.3}"))
        .arg("-i")
        .arg(source)
        .arg("-t")
        .arg(format!("{:.3}", end - start))
        .args(["-map", "0:v:0"]);
    if let Some(audio_index) = audio_index {
        command.args(["-map"]).arg(format!("0:a:{audio_index}"));
    } else {
        command.arg("-an");
    }
    if crop_mode == "blur" {
        command.args([
            "-filter_complex",
            "[0:v]split=2[bgsrc][fgsrc];[bgsrc]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,gblur=sigma=5,scale=1080:1920:flags=bicubic,setsar=1[bg];[fgsrc]scale=1080:1920:force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2,format=yuv420p[vout]",
            "-map",
            "[vout]",
        ]);
    } else {
        command.args(["-vf", &video_filter]);
    }
    command
        .args([
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "21",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
        ])
        .arg(output_path);
    let result = process::run_tracked_output(command, "Не удалось запустить ffmpeg")?;
    if !result.status.success() {
        let _ = fs::remove_file(output_path);
        return Err(String::from_utf8_lossy(&result.stderr).trim().to_string());
    }
    Ok(())
}

#[tauri::command]
async fn render_clip(
    project_id: String,
    start: f64,
    end: f64,
    audio_index: Option<u32>,
    crop_mode: String,
    app: AppHandle,
    state: tauri::State<'_, Arc<AppState>>,
) -> Result<Clip, String> {
    let state = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        if !start.is_finite() || !end.is_finite() || start < 0.0 || end <= start {
            return Err("Укажите корректные границы отрезка".to_string());
        }
        let project = {
            let _guard = lock_projects(&state)?;
            read_projects(&state)?
                .into_iter()
                .find(|project| project.id == project_id)
                .ok_or_else(|| "Проект не найден".to_string())?
        };
        if end > project.duration {
            return Err("Конец отрезка превышает длительность видео".to_string());
        }
        let media_tools_dir = state
            .media_tools_dir
            .lock()
            .map_err(|_| "Настройки FFmpeg заблокированы".to_string())?;
        let ffmpeg = binary_path("ffmpeg", media_tools_dir.as_deref())
            .ok_or_else(|| "Укажите папку FFmpeg в настройках или установите FFmpeg.".to_string())?;
        drop(media_tools_dir);
        let output_dir = resolve_project_clips_dir(&state.data_dir, &project.id)?;
        fs::create_dir_all(&output_dir)
            .map_err(|error| format!("Не удалось создать папку клипов: {error}"))?;
        let clip_id = Uuid::new_v4().to_string();
        let output_path = output_dir.join(format!("{clip_id}.mp4"));
        let selected_audio = audio_index.or(project.default_audio_track);
        if selected_audio.is_some_and(|index| index as usize >= project.audio_tracks.len()) {
            return Err("Выбранная аудиодорожка не найдена".to_string());
        }
        render_video(
            &ffmpeg,
            Path::new(&project.source),
            &output_path,
            start,
            end,
            selected_audio,
            &crop_mode,
        )?;
        app.asset_protocol_scope()
            .allow_file(output_path.clone())
            .map_err(|error| {
                let _ = fs::remove_file(&output_path);
                format!("Не удалось разрешить предпросмотр клипа: {error}")
            })?;
        let clip = Clip {
            id: clip_id,
            path: output_path.to_string_lossy().to_string(),
            start,
            end,
            created_at: Utc::now(),
        };
        let _guard = lock_projects(&state)?;
        let mut projects = read_projects(&state)?;
        let project = projects
            .iter_mut()
            .find(|project| project.id == project_id)
            .ok_or_else(|| {
                let _ = fs::remove_file(&output_path);
                "Проект удалён во время экспорта".to_string()
            })?;
        project.clips.insert(0, clip.clone());
        save_projects(&state, &projects)?;
        Ok(clip)
    })
    .await
    .map_err(|error| format!("Рендер клипа прерван: {error}"))?
}

#[tauri::command]
fn get_data_directory(state: tauri::State<'_, Arc<AppState>>) -> String {
    state.data_dir.to_string_lossy().to_string()
}

#[tauri::command]
fn get_media_tool_state(
    state: tauri::State<'_, Arc<AppState>>,
) -> Result<tools::MediaToolState, String> {
    let media_tools_dir = state
        .media_tools_dir
        .lock()
        .map_err(|_| "Настройки FFmpeg заблокированы".to_string())?;
    Ok(tools::state(media_tools_dir.as_deref()))
}

#[tauri::command]
fn set_media_tools_directory(
    directory: String,
    state: tauri::State<'_, Arc<AppState>>,
) -> Result<tools::MediaToolState, String> {
    let resolved = tools::resolve_tools_directory(Path::new(directory.trim()))?;
    fs::write(
        &state.media_tools_config,
        resolved.to_string_lossy().as_bytes(),
    )
    .map_err(|error| format!("Не удалось сохранить папку FFmpeg: {error}"))?;
    let mut media_tools_dir = state
        .media_tools_dir
        .lock()
        .map_err(|_| "Настройки FFmpeg заблокированы".to_string())?;
    *media_tools_dir = Some(resolved.clone());
    Ok(tools::state(Some(&resolved)))
}

#[tauri::command]
async fn install_ffmpeg(
    app: AppHandle,
    state: tauri::State<'_, Arc<AppState>>,
) -> Result<tools::MediaToolState, String> {
    if state
        .ffmpeg_installing
        .compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst)
        .is_err()
    {
        return Err("Установка FFmpeg уже выполняется".to_string());
    }
    let state_arc = state.inner().clone();
    let tools_dir = state_arc.tools_dir.clone();
    tauri::async_runtime::spawn_blocking(move || {
        let _guard = InstallFlagGuard(&state_arc.ffmpeg_installing);
        tools::install_ffmpeg(&tools_dir, |downloaded, total| {
            let _ = app.emit(
                "ffmpeg-download-progress",
                DownloadProgress { downloaded, total },
            );
        })
    })
    .await
    .map_err(|error| format!("Загрузка FFmpeg прервана: {error}"))?
}

#[tauri::command]
fn reveal_clip(path: String) -> Result<(), String> {
    let target = PathBuf::from(path)
        .canonicalize()
        .map_err(|error| format!("Файл недоступен: {error}"))?;
    if !target.is_file() && !target.is_dir() {
        return Err("Путь не является файлом или папкой".to_string());
    }
    #[cfg(windows)]
    let mut command = {
        let mut command = Command::new("explorer.exe");
        if target.is_file() {
            command.arg(format!("/select,{}", target.display()));
        } else {
            command.arg(&target);
        }
        command
    };
    #[cfg(target_os = "macos")]
    let mut command = {
        let mut command = Command::new("open");
        command.arg(if target.is_file() {
            target.parent().unwrap_or(&target)
        } else {
            &target
        });
        command
    };
    #[cfg(all(unix, not(target_os = "macos")))]
    let mut command = {
        let mut command = Command::new("xdg-open");
        command.arg(if target.is_file() {
            target.parent().unwrap_or(&target)
        } else {
            &target
        });
        command
    };
    command
        .spawn()
        .map_err(|error| format!("Не удалось открыть папку: {error}"))?;
    Ok(())
}

pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .setup(|app| {
            let data_dir = app.path().app_data_dir()?;
            let local_data_dir = app.path().app_local_data_dir()?;
            let tools_dir = local_data_dir.join("tools");
            let media_tools_config = local_data_dir.join("ffmpeg-directory.txt");
            fs::create_dir_all(&data_dir)?;
            fs::create_dir_all(&local_data_dir)?;
            fs::create_dir_all(&tools_dir)?;
            recover_project_store(&data_dir).map_err(std::io::Error::other)?;
            let configured = fs::read_to_string(&media_tools_config)
                .ok()
                .map(|value| PathBuf::from(value.trim()))
                .and_then(|path| tools::resolve_tools_directory(&path).ok());
            let media_tools_dir = configured;
            if let Some(directory) = &media_tools_dir {
                fs::write(&media_tools_config, directory.to_string_lossy().as_bytes())?;
            }
            let state = Arc::new(AppState {
                data_dir,
                tools_dir,
                media_tools_config,
                media_tools_dir: Mutex::new(media_tools_dir),
                write_lock: Mutex::new(()),
                ffmpeg_installing: AtomicBool::new(false),
            });
            let projects = read_projects(&state).map_err(std::io::Error::other)?;
            let clips_dir = state.data_dir.join("clips").canonicalize().ok();
            for project in projects {
                let source = PathBuf::from(project.source);
                if source.is_file() {
                    app.asset_protocol_scope().allow_file(source)?;
                }
                if let Some(clips_dir) = &clips_dir {
                    for clip in project.clips {
                        if let Ok(path) = PathBuf::from(clip.path).canonicalize() {
                            if path.is_file() && path.starts_with(clips_dir) {
                                app.asset_protocol_scope().allow_file(path)?;
                            }
                        }
                    }
                }
            }
            app.manage(state);
            Ok(())
        })
        .on_window_event(|_window, event| {
            if matches!(event, WindowEvent::Destroyed) {
                process::kill_all_active_processes();
            }
        })
        .invoke_handler(tauri::generate_handler![
            list_projects,
            create_project,
            delete_project,
            delete_clip,
            plan_segments,
            render_clip,
            get_data_directory,
            get_media_tool_state,
            set_media_tools_directory,
            install_ffmpeg,
            reveal_clip
        ])
        .build(tauri::generate_context!())
        .expect("KADR Studio failed to start")
        .run(|_app_handle, event| {
            if matches!(event, RunEvent::ExitRequested { .. } | RunEvent::Exit) {
                process::kill_all_active_processes();
            }
        });
}

#[cfg(test)]
mod tests {
    use super::{
        is_russian_audio, parse_probe_result, preferred_audio_track, probe_media_with,
        render_video, resolve_project_clips_dir, AudioTrack, ProbeResult,
    };

    #[test]
    fn resolve_project_clips_dir_rejects_traversal_and_accepts_uuid() {
        let data_dir = PathBuf::from("data");
        assert!(resolve_project_clips_dir(&data_dir, "../escape").is_err());
        assert!(resolve_project_clips_dir(&data_dir, "a/b").is_err());
        let id = Uuid::new_v4().to_string();
        assert_eq!(
            resolve_project_clips_dir(&data_dir, &id).unwrap(),
            data_dir.join("clips").join(&id)
        );
    }
    use std::fs;
    use std::path::PathBuf;
    use uuid::Uuid;

    fn track(audio_index: u32, is_russian: bool) -> AudioTrack {
        AudioTrack {
            audio_index,
            stream_index: audio_index,
            language: String::new(),
            title: String::new(),
            codec: String::new(),
            channels: 0,
            is_russian,
            label: String::new(),
        }
    }

    #[test]
    fn russian_language_or_title_is_detected() {
        assert!(is_russian_audio("rus", ""));
        assert!(is_russian_audio("", "Русский дубляж"));
        assert!(!is_russian_audio("eng", "Original"));
    }

    #[test]
    fn russian_track_is_preferred_over_first_track() {
        let tracks = [track(0, false), track(1, true)];
        assert_eq!(preferred_audio_track(&tracks), Some(1));
    }

    #[test]
    fn first_track_is_used_when_no_russian_track_exists() {
        let tracks = [track(0, false), track(1, false)];
        assert_eq!(preferred_audio_track(&tracks), Some(0));
        assert_eq!(preferred_audio_track(&[]), None);
    }

    #[test]
    fn ffprobe_json_extracts_audio_streams_and_russian_default() {
        let payload = r#"{"format":{"duration":"120.5"},"streams":[{"index":0,"codec_type":"video","codec_name":"h264"},{"index":1,"codec_type":"audio","codec_name":"aac","channels":2,"tags":{"language":"eng","title":"Original"}},{"index":2,"codec_type":"audio","codec_name":"aac","channels":2,"tags":{"language":"rus","title":"Dub"}}]}"#;
        let probe: ProbeResult = serde_json::from_str(payload).unwrap();
        let (duration, tracks, default_track) = parse_probe_result(probe).unwrap();
        assert_eq!(duration, 120.5);
        assert_eq!(tracks.len(), 2);
        assert_eq!(tracks[1].stream_index, 2);
        assert_eq!(default_track, Some(1));
    }

    #[test]
    #[ignore = "Downloads and verifies the FFmpeg release (~197 MiB)."]
    fn ffmpeg_import_analyze_render_roundtrip() {
        let root = std::env::temp_dir().join(format!("kadr-media-{}", Uuid::new_v4()));
        fs::create_dir_all(&root).unwrap();
        let result = (|| -> Result<(), String> {
            let (ffmpeg, ffprobe) = if let Some(local_tools) =
                std::env::var_os("KADR_TEST_FFMPEG_DIR").map(PathBuf::from)
            {
                let bin = local_tools.join("bin");
                (bin.join("ffmpeg.exe"), bin.join("ffprobe.exe"))
            } else {
                let tools = super::tools::install_ffmpeg(&root.join("tools"), |_, _| {})?;
                (
                    PathBuf::from(
                        tools
                            .ffmpeg_path
                            .ok_or_else(|| "FFmpeg path is missing".to_string())?,
                    ),
                    PathBuf::from(
                        tools
                            .ffprobe_path
                            .ok_or_else(|| "FFprobe path is missing".to_string())?,
                    ),
                )
            };
            if !ffmpeg.is_file() || !ffprobe.is_file() {
                return Err("FFmpeg test binaries were not found".to_string());
            }
            let source = root.join("source.mp4");
            let generated = super::process::hidden_command(&ffmpeg)
                .args([
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc=size=320x240:rate=25:duration=12",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=440:sample_rate=44100:duration=12",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=880:sample_rate=44100:duration=12",
                    "-map",
                    "0:v:0",
                    "-map",
                    "1:a:0",
                    "-map",
                    "2:a:0",
                    "-metadata:s:a:0",
                    "language=eng",
                    "-metadata:s:a:0",
                    "title=Original",
                    "-metadata:s:a:1",
                    "language=rus",
                    "-metadata:s:a:1",
                    "title=Russian Dub",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "ultrafast",
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    "-shortest",
                ])
                .arg(&source)
                .output()
                .map_err(|error| format!("Не удалось создать тестовое видео: {error}"))?;
            if !generated.status.success() {
                return Err(String::from_utf8_lossy(&generated.stderr)
                    .trim()
                    .to_string());
            }
            let (duration, tracks, default_track) = probe_media_with(&ffprobe, &source)?;
            if (duration - 12.0).abs() > 0.2 || tracks.len() != 2 || default_track != Some(1) {
                return Err(format!(
                    "Неожиданные метаданные: duration={duration}, tracks={}, default={default_track:?}",
                    tracks.len()
                ));
            }
            let segments = super::segments::loudness_segments(&ffmpeg, &source, duration, 4.0)?;
            if segments.len() != 2
                || (segments[0].start - 0.0).abs() > 0.01
                || (segments[1].end - duration).abs() > 0.2
            {
                return Err("Анализ пауз вернул некорректный план отрезков".to_string());
            }
            let output = root.join("clip.mp4");
            render_video(&ffmpeg, &source, &output, 1.0, 4.0, default_track, "center")?;
            let (clip_duration, clip_tracks, _) = probe_media_with(&ffprobe, &output)?;
            if (clip_duration - 3.0).abs() > 0.2 || clip_tracks.len() != 1 {
                return Err(format!(
                    "Неожиданный экспорт: duration={clip_duration}, tracks={}",
                    clip_tracks.len()
                ));
            }
            Ok(())
        })();
        let cleanup = fs::remove_dir_all(&root);
        result.unwrap();
        cleanup.unwrap();
    }
}
