use crate::process::{hidden_command, run_tracked_output};
use serde::Serialize;
use std::path::Path;

const MIN_TAIL_SECONDS: f64 = 5.0;

#[derive(Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Segment {
    pub start: f64,
    pub end: f64,
}

impl Segment {
    pub fn duration(&self) -> f64 {
        self.end - self.start
    }
}

fn merge_short_tail(segments: &mut Vec<Segment>) {
    if segments.len() >= 2
        && segments
            .last()
            .is_some_and(|segment| segment.duration() < MIN_TAIL_SECONDS)
    {
        if let Some(last) = segments.pop() {
            if let Some(previous) = segments.last_mut() {
                previous.end = last.end;
            }
        }
    }
}

pub fn equal_segments(duration: f64, clip_len: f64) -> Result<Vec<Segment>, String> {
    if !clip_len.is_finite() || clip_len <= 0.0 {
        return Err("Длина клипа должна быть больше нуля".to_string());
    }
    if !duration.is_finite() || duration <= 0.0 {
        return Err("Длительность видео должна быть больше нуля".to_string());
    }
    let mut segments = Vec::new();
    let mut start = 0.0;
    while start < duration - 0.1 {
        let end = (start + clip_len).min(duration);
        segments.push(Segment { start, end });
        start = end;
    }
    merge_short_tail(&mut segments);
    Ok(segments)
}

fn segments_near_pauses(
    duration: f64,
    target_len: f64,
    pauses: &[f64],
) -> Result<Vec<Segment>, String> {
    if !target_len.is_finite() || target_len <= 0.0 {
        return Err("Целевая длина клипа должна быть больше нуля".to_string());
    }
    if !duration.is_finite() || duration <= 0.0 {
        return Err("Длительность видео должна быть больше нуля".to_string());
    }
    let mut segments = Vec::new();
    let mut start = 0.0;
    while start < duration - 0.1 {
        let ideal = start + target_len;
        let end = if ideal >= duration - MIN_TAIL_SECONDS {
            duration
        } else {
            let lower = start + target_len * 0.6;
            let upper = start + target_len * 1.4;
            pauses
                .iter()
                .copied()
                .filter(|pause| *pause >= lower && *pause <= upper)
                .min_by(|left, right| (left - ideal).abs().total_cmp(&(right - ideal).abs()))
                .unwrap_or(ideal)
                .min(duration)
        };
        if end <= start {
            return Err("Анализ пауз вернул некорректные границы".to_string());
        }
        segments.push(Segment { start, end });
        start = end;
    }
    merge_short_tail(&mut segments);
    Ok(segments)
}

fn marker_values(stderr: &str, marker: &str) -> Vec<f64> {
    stderr
        .lines()
        .filter_map(|line| line.split_once(marker).map(|(_, rest)| rest))
        .filter_map(|rest| {
            rest.trim()
                .split(|character: char| character.is_whitespace() || character == '|')
                .next()
                .and_then(|value| value.parse::<f64>().ok())
        })
        .collect()
}

pub fn loudness_segments(
    ffmpeg: &Path,
    source: &Path,
    duration: f64,
    target_len: f64,
) -> Result<Vec<Segment>, String> {
    if !target_len.is_finite() || target_len <= 0.0 {
        return Err("Целевая длина клипа должна быть больше нуля".to_string());
    }
    if !duration.is_finite() || duration <= 0.0 {
        return Err("Длительность видео должна быть больше нуля".to_string());
    }
    let mut command = hidden_command(ffmpeg);
    command
        .args(["-hide_banner", "-i"])
        .arg(source)
        .args(["-af", "silencedetect=noise=-30dB:d=0.4", "-f", "null", "-"]);
    let result = run_tracked_output(command, "Не удалось запустить анализ пауз")?;
    if !result.status.success() {
        let stderr = String::from_utf8_lossy(&result.stderr);
        let detail = stderr
            .lines()
            .rev()
            .take(12)
            .collect::<Vec<_>>()
            .into_iter()
            .rev()
            .collect::<Vec<_>>()
            .join("\n");
        return Err(if detail.is_empty() {
            "Не удалось проанализировать аудиодорожку".to_string()
        } else {
            format!("Анализ пауз завершился ошибкой: {detail}")
        });
    }
    let stderr = String::from_utf8_lossy(&result.stderr);
    let starts = marker_values(&stderr, "silence_start:");
    let ends = marker_values(&stderr, "silence_end:");
    let mut pauses: Vec<f64> = starts
        .into_iter()
        .zip(ends)
        .map(|(start, end)| (start + end) / 2.0)
        .collect();
    pauses.sort_by(f64::total_cmp);

    segments_near_pauses(duration, target_len, &pauses)
}

fn parse_timestamp(value: &str) -> Result<f64, String> {
    let parts: Vec<&str> = value.trim().split(':').collect();
    if !(1..=3).contains(&parts.len()) {
        return Err(format!("Неверный таймкод «{value}»"));
    }
    let mut total = 0.0;
    for part in parts {
        let number = part
            .parse::<f64>()
            .map_err(|_| format!("Неверный таймкод «{value}»"))?;
        if !number.is_finite() || number < 0.0 {
            return Err(format!("Неверный таймкод «{value}»"));
        }
        total = total * 60.0 + number;
    }
    Ok(total)
}

pub fn parse_timecodes(input: &str) -> Result<Vec<Segment>, String> {
    let mut segments = Vec::new();
    for line in input.split(['\n', ';', ',']) {
        let line = line.trim();
        if line.is_empty() {
            continue;
        }
        let (start, end) = line
            .split_once('-')
            .or_else(|| line.split_once('–'))
            .ok_or_else(|| format!("Строка «{line}»: ожидается формат 00:01:10-00:01:55"))?;
        let segment = Segment {
            start: parse_timestamp(start)?,
            end: parse_timestamp(end)?,
        };
        if segment.end <= segment.start {
            return Err(format!("Строка «{line}»: конец должен быть больше начала"));
        }
        segments.push(segment);
    }
    if segments.is_empty() {
        return Err("Список таймкодов пуст".to_string());
    }
    Ok(segments)
}

#[cfg(test)]
mod tests {
    use super::{equal_segments, parse_timecodes, segments_near_pauses};

    #[test]
    fn equal_segments_merge_a_short_final_segment() {
        let segments = equal_segments(102.0, 50.0).unwrap();
        assert_eq!(segments.len(), 2);
        assert_eq!(segments[0].start, 0.0);
        assert_eq!(segments[0].end, 50.0);
        assert_eq!(segments[1].start, 50.0);
        assert_eq!(segments[1].end, 102.0);
    }

    #[test]
    fn pause_segments_choose_the_nearest_pause_inside_the_window() {
        let segments = segments_near_pauses(130.0, 40.0, &[20.0, 35.0, 47.0, 90.0]).unwrap();
        assert_eq!(segments[0].end, 35.0);
        assert_eq!(segments[1].start, 35.0);
        assert_eq!(segments[1].end, 90.0);
        assert_eq!(segments[2].start, 90.0);
        assert_eq!(segments[2].end, 130.0);
    }

    #[test]
    fn pause_segments_fall_back_to_the_target_when_no_pause_is_nearby() {
        let segments = segments_near_pauses(100.0, 40.0, &[10.0, 110.0]).unwrap();
        assert_eq!(segments[0].end, 40.0);
        assert_eq!(segments[1].end, 80.0);
        assert_eq!(segments[2].end, 100.0);
    }

    #[test]
    fn manual_timecodes_accept_seconds_and_clock_formats() {
        let segments = parse_timecodes("00:01:10-00:01:55; 70-115").unwrap();
        assert_eq!(segments.len(), 2);
        assert_eq!(segments[0].start, 70.0);
        assert_eq!(segments[0].end, 115.0);
        assert_eq!(segments[1].start, 70.0);
        assert_eq!(segments[1].end, 115.0);
    }
}
