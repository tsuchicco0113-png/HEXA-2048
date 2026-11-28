# HEXA 2048

M5Stack CardputerZero 用の 2048 パズル。**本体を傾けてタイルを滑らせる**。

- 下げた側へタイルが滑る → いったん水平に戻すと次の1手
- 本体の IMU (BMI270) を Linux の IIO (`/sys/bus/iio/devices/*/in_accel_*_raw`) から読む
- 初回に3段階の校正 (水平 / 右を下げる / 上を下げる)。持ち方・IMU の向きに関係なく合う
- キーでも遊べる (F X Z C / 矢印)
- **お助けスキル**: 合体でゲージが貯まり、満タンで単語を打つと発動
  - `WIPE` 一番小さい数を全部消す / `BOMB` 選んだ1枚を消す / `SWAP` 2枚を入れ替える
  - BOMB・SWAP は盤の上のカーソルを傾き (か FXZC) で動かして ENTER
  - 詰んでもゲージが満タンなら「ピンチ! スキルで逆転」
- **キャラ**: 右に表情が変わるキャラ (ふつう / 合体で喜ぶ / 空きが2マス以下で汗 / 詰みでしょんぼり)
  - `assets/mascot/idle.png` か HEXA CLIP の `~/hexaclip/assets/mascot/idle.png` があればゴマエビちゃん
    (happy.png / sweat.png / sad.png も置けば表情ごとに切替。無ければ idle に汗やキラキラを重ねる)
  - 絵が無ければ内蔵の六角ロボ (ドット絵)。`*.png` は git に入れない
- **音**: 合体した数が大きいほど高い音 (ドレミ…)。1手で何個も合体するとアルペジオ。aplay で鳴らす
- 盤面・ベスト・校正は `~/.config/hexa2048.json` に保存。次に開くと続きから

## 入れ方

```sh
git clone https://github.com/tsuchicco0113-png/hexa-2048.git ~/hexa2048
cd ~/hexa2048 && sh install.sh
sudo reboot
```

ランチャーに「HEXA 2048」が出ます。確認だけなら `hexa2048 --probe` (IMU の見つけ方と値)。

## キー

| キー | 動作 |
|---|---|
| 傾ける / F X Z C / 矢印 | 上下左右 |
| SPACE (または 0) | 今の角度を水平にする |
| G | 傾きの校正をやり直す |
| T | 傾き操作 ON/OFF |
| S | 感度 (敏感 14° / 普通 20° / 鈍め 28°) |
| V | 音 ON/OFF |
| K | キャラ切替 (ゴマエビちゃん ⇔ 六角ロボ、絵がある時) |
| W I P E / B O M B / S W A P | ゲージ満タンの時にスキル (打っている間は S などの機能キーより優先) |
| U | 1手戻す |
| N | 新しいゲーム |
| ESC | 終了 (盤面は保存) |

## PC で画面確認

```sh
python3 hexa2048.py --sim /tmp/sim   # 偽の IMU とキーで動かして PNG を保存
```
