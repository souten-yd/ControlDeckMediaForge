# ゲーム用アセット制作 — 設計・実装計画

Date: 2026-09-09
Status: 利用者依頼に基づく拡張計画 / GA-1最初のslice着手

## 1. 目標と「全部」の範囲

利用者の「ゲーム制作に必要そうな機能は全部使えるようにしたい」を、
Blender/MCPの文脈で**ゲーム用アセットの制作からエンジンへの受渡しまで**
として扱う。ゲーム本体のロジック・エンジン・レベルエディタをMediaForge内に再実装しない。
静的な小物だけを作れる状態を、この拡張全体の完成とはしない。
エンジン・ジャンル・対象機器は未指定。まずGLB/glTFを基準にするが、
Unity/Unreal/Godotへの対応を、ファイル生成だけで確認済みとはしない。

上位の正はbase-plan §12、Host境界はcontroldeck-integration-plan §18。
PR #213のGOAL-01〜10・3DS-0〜8・A〜Fは独立に保持し、残件を本計画で消さない。
3DS-X（Expert）と従来後続扱いのリグ/アニメーション等を本計画の段階へ明示する。
G9の生成3Dモデル、外部アセットのライセンス同意は別ゲートのまま。

## 2. 方針と選択理由

実行機能をMediaForge側へ拡張するCを主軸とし、Blender Skillsの制作知識は
ControlDeck向けadapter（B）で利用する。BlenderMCP常駐/addon/9876を別に導入するAは採らない。
既存のJobs/immutable revision/権限/Broker/停止/署名配布を一つの経路で守れるためである。
工程説明だけで終わらず、MCPで実行・検証・Asset参照まで返す。

- 通常のエージェント操作: bounded typed recipes。各段階でschemaを加法拡張。
- 手作業: 既存の隔離Web Blender。Blenderで操作できることとMCPから操作できることは別に表示。
- 複雑な手順: trusted templateとして型付き公開、または別権限のExpert script。
  任意Pythonを既存recipeへ紛れ込ませず、脱出negative/resource/cancelゲート後にだけ提供。
- スキル: 実際のoperation一覧/schemaと現在のscene snapshotを読む。
  上流94スキルの存在は94種の実行対応の証明ではない。実際にdirectorを読み込んだ
  OpenCode traceと生成物を受入証拠にする。固定7操作の説明の更新経路も検証する。
- UI: Createは指示中心、Library/Activity/Settingsは共通。別addon/DB/ノードエディタは作らない。

## 3. 段階・依存・成果物

2026-09-18の参照画像制作は[追加設計](research/reference-guided-3d-authoring.md)と
[実装slice表](implementation/g8-high-quality-mcp-3d-assets.md#19-reference-guided-authoring-slices-2026-09-18)に従う。
初回は汎用曲面基盤を恐竜・四足・propで評価し、Blender/MediaForge viewerでanimationまで受入する。
独立生成した正面/側面を正しい立体の証拠とせず、ReferenceSetを固定して形状/変形を別検証する。
この初回targetを既存GA-7/8のengine受入の代用にしない。

根拠は[AI Blender詳細調査](research/ai-blender-game-asset-authoring.md)、
実行時の原則は[LLM/VLM制作ガイド](agent-3d-authoring-guide.md)にまとめる。
短縮版をavailableな3d.scene_recipe.authoring_guidanceへ加法追加し、
既存media.capabilitiesから届ける。VLM可用性や自動評価実装とは分離する。

2026-09-13優先順位: 利用者指定によりWeb BlenderよりMCP制作・実物品質評価を先行する。
PR525の新GUI入口はDraftで保留し、GA-1/2/4/5を既存media.scene.*内で進める。
最初はmesh.createを加法追加する。local座標の頂点3〜4096、三角/四角face1〜4096、
face indexはstrict整数/範囲内/重複なし、重複face/未参照頂点/零面積三角を拒否する。
任意operator/Python/外部pathを受けず、smooth shadingと通常transformを指定可能にする。
既存asset/provenance/immutable revision/独立GLB検査とgeometry増幅予算を維持する。
布の開いた縁は許容し、閉じたsolidや良い変形topologyを自動保証しない。
M1実LLM試験で欠損した装甲が生成されたため、mesh.createへ加法的な
require_closed（strict bool、既定false）を追加する。trueなら全辺が逆向きの2面で
共有されることをcore/workerがallocation前に独立検査する。境界/3面以上の共有/向き不整合を拒否。
false/省略の布を壊さず、自己交差・頂点fan・体積・外向き・見た目を保証するsolid判定とは呼ばない。
このfieldは新schemaで発見した場合だけ送信し、installed旧版では未対応とする。
髪の束・衣服shell・装甲の輪郭を実Blenderで作り、構造検査と見た目の評価を分離する。
後続は選択付き編集/曲面・UV/bake・weight補正/IK・表情/動作、engine受入へ進む。
この一操作だけで高品質キャラクター、cloth/hair simulationや全GA完成としない。

調査後の依存順はM1 authored mesh/guide → M2 revision固定多視点画像 →
M3 bounded loft/sweep/局所編集 → M4 UV/PBR/bake → M5 weight補正/衣服転送/pose集 →
M6 clip/root/morph/選択engine → M7 LOD/collision/分類別generatorとする。
既存GAを縮小せず、次の小PRはM2観察surfaceの契約・実画像asset・取消/資源回収を扱う。
各段階は正規MCP実行と実物受入を要する。M1のsource試作は構造PASSだが、髪・顔・服・防具の
目標品質は未達のため、raw頂点を増やす前に観察と局所修正を優先する。
高品質判定は複数視点、近接、関節姿勢、ゲーム表示を使い、構造PASS/VLM点数だけで代替しない。
VLMへ実画像が渡らなければ視覚評価NOT TESTED。任意Pythonや外部生成へfallbackしない。
人型、クリーチャー、武器、モジュール環境、乗り物は別fixtureで評価する。

| 段階 | 制作できるもの / 実装対象 | 依存 | 実機のexit gate |
|---|---|---|---|
| GA-0 | operation/schema/capability対応表、予算・品質profile、skill実読込証拠 | 既存3DS | 新旧クライアントのschema互換、未対応を実行可と出さない |
| GA-1 | 静的prop/建物: 複製、mirror/array/Boolean、join/delete、適用transform/origin、選択付きextrude/inset/bevel、curve、cleanup/normals | GA-0 | 対称武器/家具/モジュール壁をMCPで制作、寸法・triangle・実GLB再import、旧版不変 |
| GA-2 | sculpt/high-polyとretopology、UV編集・seam/unwrap/pack、texel density、複数material slot、全PBR channel、atlas、high→low normal/AO等bake | GA-1 | 既存/生成画像を貼る→比較→採用/破棄→再実行。UV/色空間/normal方向/依存hash、low-poly形状とhigh-polyとの差の確認 |
| GA-3 | ゲーム向け最適化: LOD、triangulation、collision proxy、socket/pivot、instance/mesh統合、budget report | GA-1/2 | 各LODの実triangle/境界、collision形状、mesh/material/texture memory予算、manifestと実bytes一致 |
| GA-4 | キャラクター: armature/bone hierarchy、bind/weight painting、自動weightと補正、IK/FK、pose、morph/shape keys | GA-1/2 | 関節変形の実pose比較、joint/weight正規化、未重みvertex/影響数制限、skinned GLB再import |
| GA-5 | アニメーション: keyframe/action/clip、NLA/bake、loop、root motion、retarget、morph animation | GA-4 | 待機/歩行/攻撃clipの再生、duration/fps/loop境界/root差分、エンジン再生と旧clip保持 |
| GA-6 | 環境/VFX: terrain/foliage/scatter、procedural trusted templates、simulation bake、flipbook/sprite/impostor | GA-1/2/3 | seed再現、instance上限、cache予算、cancel/解放、ゲームで再生可能なbaked出力 |
| GA-7 | engine delivery: generic package、選択engine向けscale/axis/material/rig/collision/LOD設定、import report、必要形式のFBX/OBJ等import/export | GA-3/5/6 | 正規grant/receipt、実engineでstatic/skinned/animated asset取込、表示/再生/衝突確認。形式追加はparser/外部URI/autoexec/容量のnegative受入後 |
| GA-X | Expertのscript artifact/別権限/OS隔離・capability | 3DS-X隔離仕様/資源管理 | filesystem/network/credential/process脱出拒否、timeout/cancel/出力上限、再現可能provenance |
| GA-8 | 統合受入・署名配布/導入・回帰 | 全必須段階 | 代表static/character/environmentをskill→MCP→制作→engineまで完走、update/rollback/旧asset保持 |

GA-4等は「BlenderのGUIにメニューがある」だけで完了にしない。
GA-Xは通常操作を実装しない言い訳にしない。特定機能をExpertだけで満たす場合は
用途、権限、実行手順、再現性、残る制限を個別に記録する。
動画/音声は既存MediaForge/SonicForge公開契約を使う。音声内部codeや第二生成基盤は作らない。

## 4. GA-1最初のslice — 複製とミラー

静的prop制作の基礎としてobject.duplicateとmodifier.mirrorを追加する。
既存media.scene.create/editのrecipe@1を加法拡張し、既存7操作の意味は変えない。
旧bundleは新operationを拒否する。クライアントはavailableなsupported_operationsと
現在配信されたschemaを確認し、古いHost/workerへ新operationを送らない。

| operation | 入力 / 意味 | 上限・拒否 |
|---|---|---|
| object.duplicate | source_object_id→新object_id/name、任意のabsolute location/dimensions/rotation。mesh datablockを独立copyし元geometryを保護 | meshのみ、同ID/既存ID/不明sourceを拒否。親/constraint/animation/shape-key付きsourceは今回未対応として拒否 |
| modifier.mirror | object_id、重複なしaxes(X/Y/Z)、任意reference_object_id、merge_threshold。非破壊modifier | meshのみ、自己reference/不明referenceを拒否。1 objectにつきmirror1個、axes最大3、merge距離はlocal mesh座標で0〜0.1 |

ミラーはlocal origin、reference指定時はそのobject座標系を基準にする。
merge距離のworld換算はobject scaleの影響を受ける。メートル指定と偽らない。
中心に対称なcubeをさらにmirrorしただけで、意図した形状ができたと扱わない。
複製はmeshを独立にするが材質Assetは共有参照。copy後の材質差替えが元objectのslotを変えないことを確認。
従来どおり64操作/recipe、workerのtimeout/cancelと独立GLB検証を維持。
新機能の増幅は事前geometry予算で拒否し、巨大allocation後の検証だけに頼らない。

初回fixtureは左右支柱と梁の小型ゲート。複製先の変形が元geometryを変えないこと、
ミラーの実評価geometry/GLBに左右があること、stable IDs/材質/旧版hashを検査する。
ユニット・契約試験の後、実Blender worker/domain、署名installed MCP/OpenCodeへ順に進む。
このsliceだけでarray/Boolean/rig/animation/GA-1全体完成としない。

### GA-1 配列複製の加法slice（2026-09-10）

`modifier.array`でstatic meshへ固定個数の非破壊配列を追加する。
入力はstable `object_id`、`count`（元形状を含む2〜64）、非零の`local_offset`（XYZ）。
offsetはlocal mesh座標であり、objectのscale/rotationでworldの間隔・方向が変わる。
relative/object/curve offset、fit length、cap object、vertex mergeはこの操作には含めない。
一つのobjectにつきarrayは一つ。既存parent/constraint/animation/shape-key付きmeshを拒否する。
duplicate/mirror/bevelと組合せた増幅をallocation前に保守的に見積り、既存100万geometry予算で拒否。
GUI由来の未知array設定を安全な固定配列と仮定せず、後続の形状増幅も拒否する。
static階段をfixtureに、元meshの頂点不変、6段の実評価geometryとGLB再import後の形状・寸法、
別revisionでの移動、旧blend/GLB hash保持、過大個数/二重array/増幅予算超過の拒否を確認する。
このsliceで接合Boolean、organic weights、歩行、engine受入を代替しない。

### 4.1 次の制作受入 — 接合とシルエット

2026-09-09利用者は剣の隙間を指摘し、格好よいロボットやカメレオンの制作を希望した。
実skill/MCP呼出・322 trianglesという構造検査だけでは制作品質を満たさなかった。
次のfixtureはstylized robotとし、頭/胴/肩/腕/手/腰/脚/足の接続意図を先に定義する。
装甲の意図的な隙間と、関節/芯材がなく部品が浮いた欠陥を区別する。
正面/側面/斜めの実renderでシルエット・比率・左右対称・接合部を比較し、
評価後meshの接触/離隔と合わせて判定する。AABBの重なりだけを接触の証明にしない。
機械検査合格を「格好よい」の証明とはせず、ユーザーにpreviewを提示する。
ロボットはまずstatic prop。動く関節/rig/animationはGA-4/5の別受入。
利用者は同日、Blenderのボーンを用いた動きアニメーションも明示要求した。
Unreal Pawnではなくarmature/boneとして扱う。static段階の終了を全体完了にしない。
最初のrig sliceはbounded骨格階層とロボット部品の剛体的なbone割当て、rest/pose比較。
続いて有機モデルのvertex weights、関節変形、待機/歩行clipを実装する。
骨数/階層循環/零長bone/weight正規化/影響数/キー数を制限し、
スキンとアニメーションを含むGLBの再import・再生を確認する。
現在のscene検証/export制約を先に監査し、任意bpyを通常recipeへ開放して代用しない。
カメレオンは胴体から手足への連続面、目、指、巻いた尾が必要なorganic fixtureとして
GA-1 curve/mesh編集とGA-2 sculpt/retopologyの受入へ含める。球の寄せ集めで完成扱いにしない。

## 5. 契約・安全・リソース

### GA-5 first typed slice

2026-09-10追加: 独立した.blend検証workerが保存済みactionから`animation_settings`を
revisionの`blender.scene` factsへ加法出力する。Job結果とsnapshotで同じfactsを参照する。
sceneの実効fps、最大32件のtyped clip ID/rig ID/実action frame範囲/保存済みloop要求を報告。
`loop_requested`は保存metadataであり、実際の端点一致・速度連続・engine再生設定の合格印ではない。
一般action・不正/重複metadata・上限超過は黙って「なし」とせず`unreported_actions`へ計数する。
旧revision/旧workerでfactsが欠ける場合も「未検査」であり、clipゼロと解釈しない。
入力既定値/validationの挙動を変えず、GUI保存や材質変更後も独立検査から最新値を得る。

animation.clipを加法追加する。typed rigの既知boneに対するrest-local XYZ回転trackを
昇順frame/LINEAR補間で定義し、未指定boneは各clip内でrest回転を明示的に保持する。
frame0からframe_countまで、fps1〜60、最大600 frames/120秒、128 tracks、
1 track2〜256 keys、scene32 clips/262144 scalar keys/250000 bone-frame samplesを上限とする。
loop指定時は各trackの両端回転が一致することを検査するが、滑らかな速度連続性は別の品質検査。
同じrigのclip ID重複は既定で上書きせず拒否。明示replace=trueの場合だけ既存typed clipの
全track/name/loop/frame_countを新しい制作版内で置換する。不在IDへのreplaceは拒否する。
既存actionの構造・予算・参照を検査し、他IDから参照されるactionを巻き込まない。
旧revisionのsource/GLB、無関係なclipは不変。FPS変更/任意actionの変換は許可しない。
置換後のscene全体に同じclip/key/sample上限を適用し、上限到達時でも同容量の置換は可能にする。
既存clipはmuted NLA stashとして保存し、
新clipをactiveにする。全typed clipsはscene共通fpsとし、追加で既存clipの時間を変えない。
任意action/driver/constraint/非typed rigとの混在は拒否する。保存済みcurveを実計数して予算を再検査。
まずidleと腕振りの別clipを作り、別revisionへ追加して旧clipが不変なこと、
実frame評価とGLB再import後の同時刻の動き・duration・両端一致を検証する。
歩行/root motion/IK/retarget/有機変形はこの最初のsliceだけで完了にしない。

### GA-4 automatic binding slice（2026-09-10）

`skin.bind_auto`を加法追加する。stable `object_id`でtyped rig、`mesh_object_ids`で
1〜16個の未bind meshを指定し、Blender bone heatで分布weightを求める。既存`skin.bind`は変更しない。
rest/identityのtyped rig、独立mesh data、親/weight/constraint/animation/shape key/modifierなしを前提にする。
modifier適用・既存weightの置換は暗黙実行しない。全選択mesh合計50,000 vertices/100,000 polygons、
300,000 face corners、vertices×deform bones合計1,000,000を処理前に制限し、既存worker timeout/cancelを維持する。
finite geometry・非零の有限face area・正の非特異transform・有効なdeform bonesを検査してからCPUで実行する。
heatの成功戻り値だけを信頼せず、全頂点に既知骨の有限非負weightがあることを検査。
各頂点の上位4影響（同値はgroup index順）を残して正規化し、保存値の合計誤差1e-5未満を再検査する。
weight欠落/不正/heat失敗は別の剛体割当てへfallbackせず、工程失敗とする。
rest geometryが変わらないことも検査する。成功後のpose/clipは既存操作を用い、GLB skinを保持する。
処理は既存候補workspace内のみ。途中失敗や後続操作失敗では新revisionをcommitせず旧版を保持する。
実連続meshを2骨へbindし、複数骨影響・rest/pose/clip・GLB再import・旧版不変を検証する。
小規模fixtureの成功を複雑なキャラクター品質、weight painting、IK、歩行やengine受入の代替にしない。

### GA-4 rigid binding（既存）

armature.createでidentity transformの骨格を作成する。親は同一操作内で先に定義したboneに限定、
1回128 bones/scene合計256 bones、有限head/tail、零長と重複IDを拒否する。
skin.bindはまずロボット等の剛体部品を対象に、mesh全vertexを指定boneへweight=1で割り当てる。
既存parent/constraints/weights/armature/shape-key/animationがあるmeshは上書きせず拒否する。
pose.setは既知boneのrest-local XYZ回転を置換する。未指定boneを勝手にresetしない。
このsliceはポーズの生成であり、時間軸のaction/clipや有機モデルの分布weightsは次slice。
実bone階層・bind前後のrest形状不変・poseによるworld頂点移動・旧revision不変・
GLB skin/joints/weights再importを検証する。既存GUI骨格はtyped上限/対応条件に合う場合だけ操作する。
現段階のGLBは、全rigがtypedかつactionsなしの場合だけcurrent poseをexport restへ使用する。
元blendのbone restは変更しない。pose.setはaction/他種rigとの混在を拒否する。
既存GUI/animated入力の設定は保持し、clip対応時のrest/pose/animation選択は別受入する。

- schemaはschemas/、docs/apiと同期。追加operationと旧fixtureを両方検証する。
- 依存objectはstable ID、選択はbounded selector。任意bpy path/operator文字列/評価式を受けない。
- 選択集合、vertices/triangles、modifier増幅、texture総画素、bones/weights、frames/clips、
  simulation cache、出力bytesを工程前に制限し、評価済み結果を独立検査する。
- CPU/GPU経路を区別。GPUは処理の存続期間に対応するHost leaseとestimated_runtime_sec、
  renew、取消時の実process回収。別stageのleaseを持ったまま待たない。
- 追加の同期DB/filesystem/Blender処理をasync event loopへ入れない。
- 任意スクリプトは既存Web Blenderの存在だけで安全宣言しない。
- 稼働中Blender、外部install、利用者global設定・鍵・重みを勝手に変更しない。
- 依存・source/commit/hash/licenseは固定。未導入や未検証はunavailable/planned。
- scene/asset/revision/job基盤を再利用。失敗は新revisionをcommitせず候補・理由を保持。

## 6. 利用者の操作・モバイル

MCP: 「門を作る」→構造/予算→typed制作→preview→画像貼付→比較採用→engine export。
複雑な未対応依頼は不足工程を具体的に示し、簡略物を元依頼の完成品と偽らない。
Web: 選択sceneから同じ版を開いて詳細編集、保存/復旧/停止を一貫させる。
モバイル: Libraryの±XYZ/zoom・依頼・進捗/停止・設定を維持。
現行767px以下のGUI起動禁止はフルGUI対応ではない。将来の入力補助/
全画面/タッチ・キーボード/背景復帰を別受入し、PC推奨という説明だけで対応済みにしない。

## 7. 完了証拠と管理

各sliceに実行command、exact commit/runtime、fixture、実測、NOT TESTED、
既存画像/G8/3DS回帰、PR、署名release/installed版を記録する。
同じ制作物で作成→材質→最適化→rig/animation（該当asset）→engine取込を追跡する。
機械検査は見た目・関節変形・ゲーム内品質の代替ではない。
各engineの対応表は対象version/import設定を固定し、実機検証後だけ更新する。
計画・コード・テスト・公開・導入・実使用確認の状態を分離し、
予定日や全機能対応を根拠なく約束しない。

## 8. 2D スプライト・アニメ（2026-12-08 着手）

利用者依頼: ドット絵（スプライト）とアニメーションを作る道具群を、CLI と OpenCode（MCP）から使えるようにする。
3D と同じ Jobs・asset・provenance・Broker・MCP の道に載せる。**別の asset 基盤・別アドオンを作らない。**
既存の LLM・モデルは共有の経路で使う（独自の LLM を持たない）。同じ仕事をする経路は 1 つにする。

### 8.1 段の名前と状態

| 段 | 内容 | 状態 |
|---|---|---|
| 1A | 後処理（格子の復元）の 4 方式の比較・選定 | 完了（§8.6） |
| 1B | パレット固定・透過・分割・シート・GIF/APNG/RGB565 | 実装（`pixelart.py` `spritesheet.py`） |
| 1D | CLI・MCP（`media.sprite.*`）・OpenCode 用スキル | MCP/CLI は本チーム、スキルの文章は VFX チーム |
| 2A | klein への LoRA 読み込み | adapter は実装・実機で動作確認（`implementation-status.md` の klein の実機評価）。カタログ登録は採否の後 |
| 2B | Limbicnation/pixel-art-lora の品質比較 | 2A の後。GPU の合図の後 |
| 3A | 多方向（4/8）・タイル | `turnaround` を先に（1 体の向き）。タイルは後 |
| 3B | Wan 系の動画モデル | 後（評価候補のまま。この段では入れない） |
| 4 | 自動評価・再生成・素材管理 | 後 |

### 8.2 処理の流れ（決定論の後処理が土台）

```text
生成（FLUX.2 klein・既存の image.generate/image.edit・asset_brief.role=sprite → 既存の背景除去）
  → 格子の検出と吸着（にじんだ大きなドット → 正しい格子）
  → 縮尺（目標の大きさ 8〜256px。16/24/32/48/64/96/128 を想定）
  → パレット固定（同梱 pico8/gameboy・任意の #rrggbb 列・自動 N 色。ディザは none/floyd/bayer）
  → 輪郭線（任意）→ 足元の基準点をそろえて canvas へ置く
  → 出力: PNG・スプライトシート PNG＋Aseprite 互換 JSON・GIF・APNG・RGB565・検査
```

後処理は CPU・Pillow だけで、GPU・Broker lease を使わない。生成する recipe だけが既存の image job を経由して GPU を使う。
アニメの全コマは **同じ格子幅・同じ縮尺・同じパレット・同じ足元の点**で整える（コマごとに整えるとちらつく）。

### 8.3 道具（MCP と同名の HTTP）とその入出力 — 契約（追加のみ・以後の破壊的変更は version を上げる）

| MCP 道具 | endpoint（agent） | 役目 |
|---|---|---|
| `media.sprite.postprocess` | `/addon/v1/agent/sprite/postprocess` | 既存の画像 asset（1 枚＝静止、複数＝アニメのコマ）を、ドット絵として整えて出力する |
| `media.sprite.generate` | `/addon/v1/agent/sprite/generate` | 文から 1 体のスプライト（`kind=sprite`）か 4/8 方向（`kind=turnaround`）を作り、後処理する |
| `media.sprite.animate` | `/addon/v1/agent/sprite/animate` | 基準のスプライトから、動作の各コマを編集で作り、後処理してシートにする |
| `media.sprite.vfx`（VFX チームの Pixelbolt を接続済み） | `/addon/v1/agent/sprite/vfx` | 手続き型の VFX（爆発・火花など）のコマを作り、**同じ出力段**へ渡す。GPU・Broker lease なし |

作業場（画面）用の同じ内容: `POST /api/v1/sprite/postprocess|generate|animate|vfx`。**どれも同期**（完了まで待って結果を返す。generate/animate は数分かかり得る）。画像を描く job は通常の job として `GET /api/v1/jobs` に出るので、進捗はそこで読める。画面は長い要求に備えて非同期の入口が要るなら、この契約に `202` 版を足す（追加のみ）。

共通の入力 `sprite`（すべて任意）:

```json
{"size": 32, "canvas_height": null, "margin": 1, "grid_pitch": null,
 "palette": "pico8 | gameboy | [\"#rrggbb\", ...]", "colors": 16,
 "dither": "none | floyd | bayer", "outline": "auto | #rrggbb | null",
 "anchor": "foot | center", "resample": "box | nearest", "remove_background": true}
```

`grid_pitch`: 省略=自動、`0`=吸着しない、数値=その幅（1.5〜48）で固定。

共通の入力 `animation`（コマが複数のとき）:
`{"tag": "walk", "fps": 8, "loop": true, "columns": null, "align": "foot | none", "direction": "forward | reverse | pingpong"}`。

共通の入力 `outputs`（既定: 静止=`["png"]`、アニメ=`["sheet","gif"]`）: `png` `sheet`（PNG＋Aseprite 互換 JSON）`gif` `apng` `rgb565`
（M5Stack 向けのリトルエンディアン生バイト＋寸法の JSON。透明は 0xF81F）。

- `media.sprite.postprocess` 入力: `{"asset_ids": ["asset_..."], "name": "hero", "sprite": {}, "animation": {}, "outputs": []}`
- `media.sprite.generate` 入力: `{"prompt": "...", "kind": "sprite|turnaround", "subject": "character|object|effect", "directions": 4|8, "seed": 1, "model_id": null, "enhance_prompt": false, "name": "...", "sprite": {}, "outputs": []}`
- `media.sprite.animate` 入力: `{"base_asset_id": "asset_...", "action": "idle|walk|run|attack|hit|die|explode|custom", "description": "", "frames": 6, "poses": ["..."], "seed": 1, "name": "...", "sprite": {}, "animation": {}, "outputs": []}`（`poses` は `action=custom` 専用: コマごとの姿勢を 1 文ずつ 2〜16 個。個数がコマ数。`description` は全コマへの追記。custom で `frames` だけ渡すと 422、custom 以外へ `poses` を渡しても 422。`poses` も `frames` も無い custom は従来どおり 1 コマ）

`generate` の追加: `subject`（既定 `character`）は何を描くかの指定。`STYLE` は人物の語を持たず（「one subject centered, whole subject visible」）、`character` は「one character centered, full body」、`object` は「one object centered, whole object visible」、`effect` は「…, no people, no character」を足す。**人物でない物・効果（星灯標・標識・泡の輪など）には必ず `object` / `effect` を付ける**（付けないと画像モデルが人物を描く・AI-017）。`kind=turnaround` は `character` 固定（他は 422）。`animate` にも同名の `subject` があり、基準と同じ値を渡す。返事に `source_asset_id`（元の大きな画像。`animate` の `base_asset_id` に渡す）、`kind=turnaround` は `directions`（フレームの並び＝タグ名）。`mirror_left`（既定 true）は左向きを右向きの鏡像で作る（GPU のコマ数を減らす）。`enhance_prompt` は ControlDeck の共有 LLM（`HostAIGateway`）で文を補強し、使えなければ `warnings` に `prompt_enhancement_unavailable` を足して元の文で進む。
`animate` の追加: `idle` `bob` `bounce` `breathe` `shake` `flash` は整えた 1 枚を整数ドットでずらす手続き型（モデル・GPU なし・色が増えない・返事の `method=procedural`）。`walk` `run` `attack` `hit` `die` `explode` `custom` は基準画像から 1 コマずつ `image.edit`（`edit_mode=reference`・同じ seed）で描く（`method=keyframes`・`frame_asset_ids`）。基準が 256px 未満なら 422 `base_too_small`。

出力（共通）: `{"job_id", "status", "asset_ids": [主の PNG, 束の zip?], "files": [{"name","kind","asset_id?"}], "report": {grid, canvas, scale, palette, anchors, warnings}, "checks": [{"validator","status"}]}`。

**asset の形**: 主の出力は PNG asset（静止=スプライト、アニメ=シート）。GIF・APNG・シート JSON・RGB565 は
**1 つの zip asset**（既存の `application/zip`）に束ねる。新しい mime 型は足さない。シート JSON は provenance の
`parameters.aseprite` にも入れる。asset の parent は入力の asset、provenance の `postprocessing` に段名を並べる。
Aseprite 互換 JSON の足元の基準点は `meta.slices[name=anchor].keys[0].pivot`。

**VFX チームへ**: コマ（RGBA の `PIL.Image` の並び）を作ったら、後処理の中核 `mediaforge.spritesheet.process_frames` と
出力の登録 `mediaforge.sprite_outputs.publish`（PR2 で追加）へ渡すこと。VFX 専用の asset 基盤・書き出しは作らない。

エラー（HTTP 422 の `code`）: `invalid_sprite_request` `empty_sprite` `no_frames` `too_many_frames`（256 枚まで）
`invalid_palette_colour` `invalid_palette_size` `unknown_palette` `invalid_grid_pitch` `frame_size_mismatch`
`palette_too_large_for_gif` `asset_not_found`。

**CLI**（サーバー・GPU・モデル不要。生成は MCP から）: `./mf.sh sprite postprocess IN.png [IN2.png ...] --out DIR --name hero --size 32 --palette pico8 --outputs sheet,gif,rgb565` / `./mf.sh sprite motion IN.png --motion breathe --frames 4 --out DIR` / `./mf.sh sprite vfx ...` / `./mf.sh sprite grid IN.png` / `./mf.sh sprite palettes`。生成（文から・動作のコマ）は GPU と Broker を使うので MCP からだけ。

**`media.sprite.vfx` の入力**: `{"list": false, "find": null, "preset": "fire-explosion", "source": null, "size": [64, 64], "frames": 8, "name": "boom", "sprite": null, "animation": {}, "outputs": []}`。
`list=true` は preset 名→説明を返すだけ（job を作らない）。`preset` と `source`（Pixelbolt のソース JSON）は排他。`sprite` を省くと絵は Pixelbolt のまま
（縮めない・色を変えない）、渡すと同じ整形段（大きさ・パレット・輪郭）を通る。各コマの表示時間は Pixelbolt の値を使う（`animation.fps` は無視）。
provenance の operation は `sprite.vfx`・postprocessing に `vfx.pixelbolt`。Node が無いときは 503 `vfx_runtime_missing`（`./mf.sh node build`）。
CLI: `./mf.sh sprite vfx --list` / `--preset NAME --out DIR`。

### 8.4 統廃合（既存の経路との関係）

| 仕事 | 使う既存の経路 | 新設しない理由 |
|---|---|---|
| 画像生成・編集 | `image.generate` / `image.edit`（`asset_brief.role=sprite`、`edit_mode=reference|multi_reference`） | 同じ klein・同じ Broker lease・同じ provenance |
| 背景除去 | `cutout.py` `matting.py`（生成 job の中で実行済み。不透明な入力の平らな背景は `cut_out_background`） | 既存の実績（唐揚げダンジョン）をそのまま使う |
| プロンプトの補強 | `host/ai.py` `HostAIGateway`（ControlDeck の `llm-addon-ai` の共有ルート） | MediaForge に LLM を持たない |
| 決定論の合成と asset 登録 | `compose_record` と同じ流儀（job を作り、`store.register_asset`） | 同じ台帳・同じ画面 |
| LoRA | `custom_models.py` の仕組み（2A） | 差し込み口を増やさない |
| 逐次の複数 job の束ね | `media.generate.batch` の流儀（順に投入・`keep_worker_warm`） | 別のスケジューラを作らない |

### 8.5 できないこと・後でやること

- 動画モデル（Wan 系）は評価候補のまま。この段では入れない（3B）。
- Pixel Art LoRA は未導入（klein は `supports_lora=false`）。採否と実機の品質比較は 2A/2B（GPU の合図の後）。
- RD Flow 64 は重みが非商用でサービス提供不可のため入れない。
- 自動評価（見た目の良し悪し）・再生成は 4。機械の検査（ループの継ぎ目・色のぶれ・足元のずれ）は 1B に含む。
- タイル（継ぎ目なしの地面）は 3A の後半。

### 8.6 後処理の選定（1A）— 4 方式を同じ入力で比べた

比較対象と取得（コードは `/data2tb/game2d-upstream/` と使い捨ての venv で読んで動かした。MediaForge へは取り込んでいない）:

| 方式 | 版・SHA | ライセンス | 依存 |
|---|---|---|---|
| unfake.py | PyPI 1.0.7 | MIT | numpy・opencv・pillow（Rust 拡張） |
| Pixel Snapper | PyPI pixel-snapper 0.1.0（元: Hugo-Dz/spritefusion-pixel-snapper） | MIT | なし（Rust 拡張） |
| proper-pixel-art | PyPI 2.0.0 | MIT | numpy・scipy・opencv・av・pyyaml |
| PixelDetector | Astropulse/pixeldetector `6267db449241135515a6252f46db119f446683b0` | MIT | numpy・scipy・pillow |
| **自作（採用）** | `backend/mediaforge/pixelart.py` | 本リポジトリ | Pillow のみ |

入力: 16×24 のスプライトを 1 ドット 5.3〜18.4px（整数でない幅）に拡大し、ガウスぼかし・ノイズ・JPEG を掛けた 1024px 級の合成画像 8 種。
合格 = ドット数が一致し、色が合うこと。

| 方式 | 格子の復元（8 件中の完全一致） | 1 枚の時間 |
|---|---|---|
| 自作（山の間隔から幅を推定し、山へ吸着する境界） | 6 件（残りは強いぼかし 2.0 の未検出と JPEG q40 の 1 行ずれ） | 0.03〜0.16 秒 |
| Pixel Snapper | 1 件（他は ±1〜数ドットのずれ） | 0.1〜0.5 秒 |
| proper-pixel-art | 0 件（±1〜4 ドットのずれ） | 0.3〜1.2 秒 |
| unfake.py | 0 件（半分の大きさへ潰れる、または ±1） | 0.1〜0.3 秒 |
| PixelDetector | 0 件（山の間隔の中央値が 3px 前後になり、3 倍の細かさへ分割） | 0.6〜1.9 秒 |

結論: 他の 4 方式は依存が重い（numpy・scipy・opencv・Rust 拡張）うえ、この入力では格子の復元が自作を下回った。
core に numpy を入れずに済み、版の固定や LICENSE の持ち込みも要らないため、**自作を採用**する。
合成画像による比較であり、klein の実出力での再比較は GPU の合図の後に行う（同じ 8 件の表に実画像の行を足す）。
考え方の出どころ（コードは写していない）: unfake.js の「格子推定→ドット代表色」、Pixel Snapper の「縁の山の周期性から格子を切る」。

### 8.7 VFX チームの提案（docs/design-sprite-recipes-proposal.md）への判断

| 提案 | 判断 |
|---|---|
| `media.sprite.vfx` を同じ出力段へ | 採用・実装済み（`sprite_outputs.render_vfx_assets`） |
| 引数に tuple のスキーマを使わない | 採用（`size` は長さ 2 の配列。全スキーマで `prefixItems` を使わない） |
| MCP は名詞ごとの op に畳む | 採用（`media.sprite.*` は 4 本。増やす前に既存の引数で足りるか確かめる） |
| 検査の閾値（孤立画素 2%・欠け 2%・背景残り 93%・単色 0.035・バンディング） | **実画像で確かめてから**決める。いまの検査は半透明・足元・色のぶれ・ループ継ぎ目・隣接差の跳ね（合成画像で閾値を確認済み）。klein の実出力は GPU の合図の後 |
| N×16 で生成して 1/16 に縮める | 2A/2B の実測で決める（採否は未定。`generate` の `size` を生成寸法に写す形にしておく） |
| 手続き的な動き（bounce/bob/breathe/shake/pulse/flash） | 採用予定。`animate` の `action` のうち idle 系を決定論の変形で作り、足りない動きだけ編集へ回す（PR3） |
| キャラクター台帳 | 4 の段で（`base_asset_id`＋provenance の系譜で足りる間は新しい台帳を作らない） |
| 結果に `look`（貼り合わせ）と `hint` | `hint` は 422 に追加済み（vfx）。`look` は PR3 で検討 |

### 8.8 sprite-forge-mcp の「関門」の取り込み（考え方のみ・コードは写していない）

出どころ: kitepon/sprite-forge-mcp（MIT・commit fdb346d）。ComfyUI+CUDA 前提なので丸ごとは入れず、
画像モデルの失敗を機械の関門にした部分だけを既存の後処理・検査へ足した。モデル群の移植は別チーム。

| 候補 | 判断 | 実装 |
|---|---|---|
| 閉じた背景の漏れ | 採用（強化） | `cutout` は閉じた穴の 1 画素外側の混ざり色の輪も半透明に。透過を持つ入力（matting 済み）は `pixelart.clear_key_leaks` が鍵色の不透明画素を消し、`sprite.enclosed_background` が検査（8 画素以上か不透明の 0.5% 以上で不合格・1〜7 画素は警告）。上流の「黒の漏れ」は黒を鍵にしないので不要（鍵は FLAT_BACKGROUND_RGB） |
| 差分の版の位置合わせ | 採用 | `spritesheet.inspect_variants`（canvas 一致・外接矩形の中心差 1.0px 以内。`sprite.variant_canvas` / `sprite.variant_alignment`）と `align_variant`（整数画素の合わせ直し・拡縮なし・キャンバス辺の 1/8 超は別物として動かさない）。`media.sprite.animate` の `align_to_base: true` で有効（被弾・ダメージ版向け） |
| 透過の角 | 統合 | 既存の `binary_alpha` の隣に `sprite.transparent_corners`（四隅が不透明なら警告）。静止画にも検査を走らせるようにした |
| 様式の固定 | 既にある | `STYLE`（題材の語は `subject` で `style_for` が差し込む）を generate/edit の先頭へ必ず付ける。足したのは様式を崩す語（anime・gradient 等）の検出と警告（`style_conflict:`）のみ。黙って消さない |
| 採用の記録 | 採用（加法） | keyframes の provenance `parameters.adoption`（候補 asset・seed・pose・関門の結果・基準合わせの有無） |
| キャラクターの記録（bible） | 後回し（設計メモ） | 上流 bible.py は ink マスクから頭・胴の比率と主要色を測り、モデルシートへ貼る。MediaForge では `base_asset_id` と provenance の系譜で足りる間は作らない。作るなら provenance に `character_ref`（基準 asset・パレット・比率）を足し、新しい台帳は作らない |

閾値は合成画像で決めた。klein の実出力 5 体での確認は 2026-12-08（`implementation-status.md`）。

### 8.9 `media.sprite.model`（SpriteKiln の取り込み・2026-12-08）

機体・乗り物・方向で動くキャラを、**YAML（骨格・3D の形・材質・動き）で書いて CPU で描く**道具。方向とコマでぶれない。
AI が書く → `validate` → 描く → 見て直す、の流れを前提にする。契約（追加のみ）:

- **入口は 1 つ**: `media.sprite.model`（`/addon/v1/agent/sprite/model`、画面用 `/api/v1/sprite/model`）。新しい道具を増やさず `op` に畳む:
  `validate`（line・column つきのエラーと警告）、`render`（asset を作る）、`review`（数値の講評。画像を見られない側向け）、`schema`（JSON Schema と手引き `topic`）、`examples`（CC0 の例・テンプレート・キット）。
- 入力: `{"op", "yaml"(≤128KiB), "directions", "animations", "size"(8..256), "draft", "name", "topic", "example", "outputs"}`。YAML は文字列で受け、ホストのパスは受けない。
- **安全**: 専用 venv（`runtimes/spritekiln/.venv`・版固定）の `python -I -m spritekiln` を、配列引数・使い捨ての作業フォルダ・最小の環境変数・時間の上限・スレッド 4 までで呼ぶ。
  実行前に `sprite_model_scan.py` が、複数文書・エイリアス・節の数と深さ・`palette`/`extends`/`use.kit`/`review.background` のパス（名前だけ許す）・`name`・`size`・動作とコマ数の上限を検査する。
- **出力の載せ方**（既存の出力段 `sprite_outputs.publish` を使い、別の基盤は作らない）: 主は atlas PNG、`sheet` は zip に Aseprite 互換 JSON（**配列形**・`frameTags`=`<動作>_<方向>`・
  足元は既存と同じ `meta.slices[name=anchor].keys[0].pivot`（整数）・SpriteKiln 固有のイベント／ソケット／時間／方向／カメラは `spritekiln` ブロック）・`_normal.png`・`_emissive.png`・`qa.json`、
  `gif` は SpriteKiln の 8 方向プレビューとコンタクトシート、`apng`/`rgb565` は動作×方向ごと。`draft=true` は atlas を作らずコンタクトシートが主になる。検査は SpriteKiln の QA を `checks` へ。
  provenance は operation=`sprite.model`・postprocessing に `model.spritekiln`・parameters に YAML と版。
- **既存の道具との関係**: 1 枚絵・有機的な絵は `generate`、エフェクトは `vfx`、機体・方向で動くキャラは `model`。
- **採否の測定**: `numba`（`fast`）は knight の idle 12 コマで 6s → 2s（初回のコンパイルは約 10s）なので採用。`[mcp]` は MediaForge が MCP を持つので入れない。
- エラー（422）: `invalid_model_spec`（YAML・検査）`model_failed`、503 `model_runtime_missing`（`./mf.sh env build spritekiln`）。
