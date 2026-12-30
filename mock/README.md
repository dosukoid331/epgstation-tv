# epgstation-mock

epgstation-tvの動作確認に使うEPGStation APIのモックサーバーです。予約、ルール、録画の変更はメモリー上だけに保持し、再起動すると元に戻ります。

## 起動

uvと、PATHの通ったffprobeが必要です。

```sh
uv run epgstation-mock
```

`config.toml` の `host`（0.0.0.0）と `port` で待ち受けます。ポートは `--port` でも指定できます。

アプリの設定画面で、サーバーURLに `http://<PCのIPアドレス>:<ポート>` を入力します。

## データ

データはリポジトリに含めていません。`data/` に次のとおり置いてください。

| 場所 | 内容 |
| --- | --- |
| `data/api/` | EPGStationの応答（`isHalfWidth=true`）。テレビサービス（`type` が1）だけを含めます。`schedules.json` は約7日分の番組表です |
| `data/logos/` | `<放送局ID>.png` |
| `data/ts/` | 録画したままのTS |

録画、予約、ルールは、番組表にある番組を使ったダミーです。シリーズ（同じ `ruleId` の録画）、録画中、プロテクト、受信が欠けた録画、重複・除外・競合の予約、時間指定予約、無効のルール、最終回（`[終]`）を録画して予約が残っていないルールを含めます。録画の `videoFiles` の `size` は録画全体の大きさで、TSの大きさとは異なります。受信が欠けた録画は、番組の長さに対して `size` を小さくしています。

`recording.json` の録画と、同じ `programId` の予約は、起動時に同じ放送局で放送中の番組に置き換えます。

録画とライブ配信で流すTSは、`config.toml` で対応付けます。

| 項目 | 内容 |
| --- | --- |
| `recorded_ts` | 録画IDとTS |
| `live_ts` | 放送局IDとTS |
| `default_ts` | 対応付けの無い録画と放送局のTS。放送波ごとに指定します。`channels.json` に無い放送局は `other` を使います |

ライブ配信では、TSをPCRの時刻に合わせた速度で繰り返し送ります。

現在時刻が番組表の範囲外の場合は、番組、録画、予約の時刻を日単位でずらし、番組表の初日を今日にします。`config.toml` の `shift_days` に日数を書くと、ずらす日数を固定できます。

## 動作確認用の操作

`GET /mock/reserve?channelId=<放送局ID>&in=<開始までの秒数>&dur=<長さの秒数>&name=<名前>` で、まもなく始まる時間指定予約を追加します。

## ツール

| コマンド | 内容 |
| --- | --- |
| `uv run tools/tsinfo.py <TS>` | PCRの間隔、ビットレート、PMT、音声PESを集計します |
| `uv run tools/tsinfo.py <TS>@<サービスID>` | 複数のサービスを含むTSで、サービスを指定して集計します |
