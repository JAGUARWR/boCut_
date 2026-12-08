use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::time::Duration;
use zip::ZipArchive;

const RELEASE_API: &str =
    "https://api.github.com/repos/FFmpeg-Builds/FFmpeg-Builds/releases/tags/latest";
const ARCHIVE_NAME: &str = "ffmpeg-master-latest-win64-gpl.zip";
const CHECKSUMS_NAME: &str = "checksums.sha256";
const MAX_ARCHIVE_BYTES: u64 = 256 * 1024 * 1024;
const DOWNLOAD_CHUNK_BYTES: u64 = 4 * 1024 * 1024;

#[derive(Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct MediaToolState {
    pub available: bool,
    pub ffmpeg_path: Option<String>,
    pub ffprobe_path: Option<String>,
}

#[derive(Deserialize)]
struct Release {
    assets: Vec<ReleaseAsset>,
}

#[derive(Deserialize)]
struct ReleaseAsset {
    name: String,
    size: u64,
    digest: Option<String>,
    browser_download_url: String,
}

pub fn state(custom_directory: Option<&Path>) -> MediaToolState {
    let ffmpeg_path = super::binary_path("ffmpeg", custom_directory);
    let ffprobe_path = super::binary_path("ffprobe", custom_directory);
    state_from_paths(ffmpeg_path, ffprobe_path)
}

pub fn resolve_tools_directory(path: &Path) -> Result<PathBuf, String> {
    if !path.is_dir() {
        return Err("Выбранная папка FFmpeg не найдена".to_string());
    }
    let executable = |name: &str| {
        if cfg!(windows) {
            format!("{name}.exe")
        } else {
            name.to_string()
        }
    };
    let directory = [path.to_path_buf(), path.join("bin")]
        .into_iter()
        .find(|candidate| {
            candidate.join(executable("ffmpeg")).is_file()
                && candidate.join(executable("ffprobe")).is_file()
        })
        .ok_or_else(|| {
            "В папке должны находиться ffmpeg и ffprobe (или подпапка bin)".to_string()
        })?;
    verify_executable(&directory.join(executable("ffmpeg")), &executable("ffmpeg"))?;
    verify_executable(
        &directory.join(executable("ffprobe")),
        &executable("ffprobe"),
    )?;
    directory
        .canonicalize()
        .map_err(|error| format!("Не удалось открыть папку FFmpeg: {error}"))
}

fn state_at(tools_dir: &Path) -> MediaToolState {
    let ffmpeg = tools_dir.join(if cfg!(windows) {
        "ffmpeg.exe"
    } else {
        "ffmpeg"
    });
    let ffprobe = tools_dir.join(if cfg!(windows) {
        "ffprobe.exe"
    } else {
        "ffprobe"
    });
    state_from_paths(
        ffmpeg.is_file().then_some(ffmpeg),
        ffprobe.is_file().then_some(ffprobe),
    )
}

fn state_from_paths(ffmpeg_path: Option<PathBuf>, ffprobe_path: Option<PathBuf>) -> MediaToolState {
    MediaToolState {
        available: ffmpeg_path.is_some() && ffprobe_path.is_some(),
        ffmpeg_path: ffmpeg_path.map(|path| path.to_string_lossy().to_string()),
        ffprobe_path: ffprobe_path.map(|path| path.to_string_lossy().to_string()),
    }
}

fn release_asset<'a>(release: &'a Release, name: &str) -> Result<&'a ReleaseAsset, String> {
    release
        .assets
        .iter()
        .find(|asset| asset.name == name)
        .ok_or_else(|| format!("В релизе FFmpeg отсутствует файл {name}"))
}

fn digest_value(asset: &ReleaseAsset) -> Result<&str, String> {
    asset
        .digest
        .as_deref()
        .and_then(|value| value.strip_prefix("sha256:"))
        .ok_or_else(|| format!("GitHub не опубликовал SHA-256 для {}", asset.name))
}

fn download_range(
    client: &reqwest::blocking::Client,
    asset: &ReleaseAsset,
    start: u64,
    end: u64,
) -> Result<Vec<u8>, String> {
    let expected_len = end - start + 1;
    let expected_range = format!("bytes {start}-{end}/{}", asset.size);
    let mut last_error = String::new();
    for attempt in 0..3 {
        let result = (|| {
            let response = client
                .get(&asset.browser_download_url)
                .header(reqwest::header::RANGE, format!("bytes={start}-{end}"))
                .header(reqwest::header::ACCEPT_ENCODING, "identity")
                .timeout(Duration::from_secs(120))
                .send()
                .and_then(reqwest::blocking::Response::error_for_status)
                .map_err(|error| format!("Не удалось скачать диапазон {start}-{end}: {error}"))?;
            if response.status() != reqwest::StatusCode::PARTIAL_CONTENT {
                return Err(format!("Сервер не подтвердил диапазон {start}-{end}"));
            }
            let content_range = response
                .headers()
                .get(reqwest::header::CONTENT_RANGE)
                .and_then(|value| value.to_str().ok());
            if content_range != Some(expected_range.as_str()) {
                return Err(format!(
                    "Сервер вернул неверный диапазон для {asset_name}",
                    asset_name = asset.name
                ));
            }
            if response
                .content_length()
                .is_some_and(|length| length != expected_len)
            {
                return Err(format!(
                    "Размер диапазона {start}-{end} не совпадает с запросом"
                ));
            }
            let mut chunk = Vec::with_capacity(expected_len as usize);
            response
                .take(expected_len + 1)
                .read_to_end(&mut chunk)
                .map_err(|error| format!("Не удалось прочитать диапазон {start}-{end}: {error}"))?;
            if chunk.len() as u64 != expected_len {
                return Err(format!("Диапазон {start}-{end} получен не полностью"));
            }
            Ok(chunk)
        })();
        match result {
            Ok(chunk) => return Ok(chunk),
            Err(error) => {
                last_error = error;
                if attempt < 2 {
                    std::thread::sleep(Duration::from_secs(1 << attempt));
                }
            }
        }
    }
    Err(last_error)
}

fn download_asset(
    client: &reqwest::blocking::Client,
    asset: &ReleaseAsset,
    destination: &Path,
    progress: &mut dyn FnMut(u64, u64),
) -> Result<String, String> {
    if asset.size == 0 || asset.size > MAX_ARCHIVE_BYTES {
        return Err(format!(
            "Недопустимый размер файла {}: {} байт",
            asset.name, asset.size
        ));
    }
    if !asset
        .browser_download_url
        .starts_with("https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/download/")
    {
        return Err(format!("Неожиданный источник файла {}", asset.name));
    }
    let mut file = OpenOptions::new()
        .create_new(true)
        .write(true)
        .open(destination)
        .map_err(|error| format!("Не удалось создать временный файл: {error}"))?;
    let mut hasher = Sha256::new();
    let mut total = 0_u64;
    if asset.size > DOWNLOAD_CHUNK_BYTES {
        while total < asset.size {
            let end = (total + DOWNLOAD_CHUNK_BYTES - 1).min(asset.size - 1);
            let chunk = download_range(client, asset, total, end)?;
            hasher.update(&chunk);
            file.write_all(&chunk)
                .map_err(|error| format!("Не удалось записать {}: {error}", asset.name))?;
            total += chunk.len() as u64;
            progress(total, asset.size);
        }
    } else {
        let mut response = client
            .get(&asset.browser_download_url)
            .timeout(Duration::from_secs(120))
            .send()
            .and_then(reqwest::blocking::Response::error_for_status)
            .map_err(|error| format!("Не удалось скачать {}: {error}", asset.name))?;
        if response
            .content_length()
            .is_some_and(|length| length != asset.size)
        {
            return Err(format!(
                "Размер {} не совпадает с опубликованным релизом",
                asset.name
            ));
        }
        let mut buffer = [0_u8; 128 * 1024];
        loop {
            let count = response
                .read(&mut buffer)
                .map_err(|error| format!("Ошибка загрузки {}: {error}", asset.name))?;
            if count == 0 {
                break;
            }
            total += count as u64;
            if total > asset.size || total > MAX_ARCHIVE_BYTES {
                return Err(format!(
                    "Загрузка {} превысила ожидаемый размер",
                    asset.name
                ));
            }
            hasher.update(&buffer[..count]);
            file.write_all(&buffer[..count])
                .map_err(|error| format!("Не удалось записать {}: {error}", asset.name))?;
            progress(total, asset.size);
        }
    }
    file.sync_all()
        .map_err(|error| format!("Не удалось записать {} на диск: {error}", asset.name))?;
    if total != asset.size {
        return Err(format!(
            "Загрузка {} неполная: {} из {} байт",
            asset.name, total, asset.size
        ));
    }
    let actual = format!("{:x}", hasher.finalize());
    if actual != digest_value(asset)? {
        return Err(format!("SHA-256 файла {} не совпал с GitHub", asset.name));
    }
    Ok(actual)
}

fn archive_checksum(checksums: &[u8]) -> Result<String, String> {
    let content = std::str::from_utf8(checksums)
        .map_err(|error| format!("Файл контрольных сумм имеет неверную кодировку: {error}"))?;
    content
        .lines()
        .find_map(|line| {
            let mut fields = line.split_whitespace();
            let digest = fields.next()?;
            let name = fields.next()?.trim_start_matches('*');
            (name == ARCHIVE_NAME).then(|| digest.to_string())
        })
        .ok_or_else(|| format!("В {CHECKSUMS_NAME} нет контрольной суммы {ARCHIVE_NAME}"))
}

fn extract_executable(
    archive: &mut ZipArchive<File>,
    name: &str,
    destination: &Path,
) -> Result<(), String> {
    let mut matched = None;
    for index in 0..archive.len() {
        let entry = archive
            .by_index(index)
            .map_err(|error| format!("Не удалось прочитать архив FFmpeg: {error}"))?;
        let entry_name = entry.name().replace('\\', "/");
        if entry_name
            .rsplit('/')
            .next()
            .is_some_and(|base| base.eq_ignore_ascii_case(name))
        {
            matched = Some(index);
            break;
        }
    }
    let index = matched.ok_or_else(|| format!("В архиве FFmpeg не найден {name}"))?;
    let mut entry = archive
        .by_index(index)
        .map_err(|error| format!("Не удалось открыть {name} в архиве: {error}"))?;
    if entry.size() < 5_000_000 || entry.size() > 200 * 1024 * 1024 {
        return Err(format!(
            "Недопустимый размер {name} в архиве: {} байт",
            entry.size()
        ));
    }
    let mut output = OpenOptions::new()
        .create_new(true)
        .write(true)
        .open(destination)
        .map_err(|error| format!("Не удалось создать {name}: {error}"))?;
    let extracted = std::io::copy(&mut entry, &mut output)
        .map_err(|error| format!("Не удалось извлечь {name}: {error}"))?;
    output
        .sync_all()
        .map_err(|error| format!("Не удалось записать {name}: {error}"))?;
    if extracted != entry.size() {
        return Err(format!("Файл {name} извлечён не полностью"));
    }
    Ok(())
}

fn verify_executable(path: &Path, name: &str) -> Result<(), String> {
    let output = super::process::hidden_command(path)
        .arg("-version")
        .output()
        .map_err(|error| format!("Не удалось проверить {name}: {error}"))?;
    if !output.status.success() {
        return Err(format!("Проверка {name} завершилась с ошибкой"));
    }
    let version = String::from_utf8_lossy(&output.stdout);
    let expected = name.strip_suffix(".exe").unwrap_or(name);
    if !version
        .lines()
        .next()
        .unwrap_or_default()
        .starts_with(expected)
    {
        return Err(format!("Файл {name} не прошёл проверку версии"));
    }
    Ok(())
}

fn replace_pair(staged: &[(PathBuf, PathBuf)]) -> Result<(), String> {
    let backups: Vec<(PathBuf, PathBuf)> = staged
        .iter()
        .map(|(_, destination)| {
            let backup = destination.with_extension("exe.bak");
            (destination.clone(), backup)
        })
        .collect();
    for (_, backup) in &backups {
        if backup.exists() {
            fs::remove_file(backup)
                .map_err(|error| format!("Не удалось удалить резервный файл: {error}"))?;
        }
    }
    let mut prepared: Vec<(&PathBuf, &PathBuf)> = Vec::new();
    for (destination, backup) in &backups {
        if destination.exists() {
            if let Err(error) = fs::rename(destination, backup) {
                for (original, saved) in prepared.iter().rev() {
                    let _ = fs::rename(saved, original);
                }
                return Err(format!("Не удалось подготовить обновление FFmpeg: {error}"));
            }
            prepared.push((destination, backup));
        }
    }
    for (source, destination) in staged {
        if let Err(error) = fs::rename(source, destination) {
            for (_, installed) in staged {
                if installed.exists() {
                    let _ = fs::remove_file(installed);
                }
            }
            for (original, backup) in &backups {
                if backup.exists() {
                    let _ = fs::rename(backup, original);
                }
            }
            return Err(format!("Не удалось установить FFmpeg: {error}"));
        }
    }
    for (_, backup) in backups {
        if backup.exists() {
            fs::remove_file(backup)
                .map_err(|error| format!("Не удалось удалить резервную копию FFmpeg: {error}"))?;
        }
    }
    Ok(())
}

pub fn install_ffmpeg(
    tools_dir: &Path,
    mut progress: impl FnMut(u64, u64),
) -> Result<MediaToolState, String> {
    if state_at(tools_dir).available {
        return Ok(state_at(tools_dir));
    }
    fs::create_dir_all(tools_dir)
        .map_err(|error| format!("Не удалось создать папку инструментов: {error}"))?;
    let client = reqwest::blocking::Client::builder()
        .user_agent("KADR-Studio/0.1.0")
        .connect_timeout(Duration::from_secs(30))
        .timeout(Duration::from_secs(1800))
        .build()
        .map_err(|error| format!("Не удалось настроить загрузку FFmpeg: {error}"))?;
    let release_bytes = client
        .get(RELEASE_API)
        .send()
        .and_then(reqwest::blocking::Response::error_for_status)
        .and_then(reqwest::blocking::Response::bytes)
        .map_err(|error| format!("Не удалось получить метаданные FFmpeg: {error}"))?;
    let release: Release = serde_json::from_slice(&release_bytes)
        .map_err(|error| format!("Не удалось прочитать метаданные FFmpeg: {error}"))?;
    let archive_asset = release_asset(&release, ARCHIVE_NAME)?;
    let checksums_asset = release_asset(&release, CHECKSUMS_NAME)?;
    let archive_path = tools_dir.join(format!("{ARCHIVE_NAME}.part"));
    let checksums_path = tools_dir.join(format!("{CHECKSUMS_NAME}.part"));
    let ffmpeg_staged = tools_dir.join("ffmpeg.installing.exe");
    let ffprobe_staged = tools_dir.join("ffprobe.installing.exe");
    let install_result = (|| {
        for path in [
            &archive_path,
            &checksums_path,
            &ffmpeg_staged,
            &ffprobe_staged,
        ] {
            if path.exists() {
                fs::remove_file(path)
                    .map_err(|error| format!("Не удалось очистить временный файл: {error}"))?;
            }
        }
        download_asset(&client, checksums_asset, &checksums_path, &mut |_, _| {})?;
        let checksum_bytes = fs::read(&checksums_path)
            .map_err(|error| format!("Не удалось прочитать контрольные суммы: {error}"))?;
        let expected_archive = archive_checksum(&checksum_bytes)?;
        if expected_archive != digest_value(archive_asset)? {
            return Err("Контрольные суммы релиза GitHub не совпали".to_string());
        }
        download_asset(&client, archive_asset, &archive_path, &mut progress)?;
        let archive_file = File::open(&archive_path)
            .map_err(|error| format!("Не удалось открыть архив FFmpeg: {error}"))?;
        let mut archive = ZipArchive::new(archive_file)
            .map_err(|error| format!("Архив FFmpeg повреждён: {error}"))?;
        extract_executable(&mut archive, "ffmpeg.exe", &ffmpeg_staged)?;
        extract_executable(&mut archive, "ffprobe.exe", &ffprobe_staged)?;
        verify_executable(&ffmpeg_staged, "ffmpeg.exe")?;
        verify_executable(&ffprobe_staged, "ffprobe.exe")?;
        replace_pair(&[
            (ffmpeg_staged.clone(), tools_dir.join("ffmpeg.exe")),
            (ffprobe_staged.clone(), tools_dir.join("ffprobe.exe")),
        ])?;
        Ok(())
    })();
    for path in [
        &archive_path,
        &checksums_path,
        &ffmpeg_staged,
        &ffprobe_staged,
    ] {
        let _ = fs::remove_file(path);
    }
    install_result?;
    Ok(state_at(tools_dir))
}
