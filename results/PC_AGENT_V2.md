# Fastly Windows PC Agent — Отчёт `PC_AGENT_V2` (100 задач)

## 1. Аудит мультимодальности и честные ограничения
- **Модель:** `Qwen4-35B-A3B-Uncensored-Heretic-v2-UD-IQ4_XS` (контекст `1 048 576`, `max_tokens=131 072`, `kv=q4`, `mtp=2`, `STRATA_MFLASHKV_RAM_MB=1024`).
- **Фактический HTTP-запрос с изображением (`image_url`, красный фон + `7429`):** HTTP **`400`**, ответ `{"error": {"message": "image input needs --mmproj", "type": "invalid_request_error"}}`, `saw_pixels=False`.
- **Проверка весов GGUF:** `0` визуальных тензоров, `mmproj*.gguf` отсутствует (только метаданные `qwen4exp.ple.image_token_id`).
- **Что реально используется для невидимых через `UIA` элементов:** локальный оконный захват **`PrintWindow(PW_RENDERFULLCONTENT)` / `BitBlt(GetDC(hwnd))` + `OpenCV CV` детектор объектов и движения (CPU, `0` доп. VRAM) + нативный Windows 11 `WinRT OCR` (`en-US`, `ru`)**. **`OCR` и `OpenCV` НЕ выдаются за полноценную VLM.**
- **Браузерные задачи (`Edge`):** когда сессия Windows заблокирована (`LockApp`), `Chromium` скрывает дерево `DOM` от системного `UIA` (оставляя только `5` оконных кнопок); для изолированных тестовых браузерных окон подключён локальный мост доступности `CDP` (`127.0.0.1`, случайный порт), прозрачно помечаемый в ответах как `source=cdp_ax`. Нативные окна `WPF`/`WinForms` и без-`UIA` холсты работают строго через `PersistentUiaWorker`, `PrintWindow`, `WinRT OCR` и `OpenCV`.
- **Доставка кликов:** основной путь — Win32 `SendInput`; в неинтерактивной фоновой консоли (где `SendInput` возвращает `0/2`) используется прозрачно помечаемый оконный откат `PostMessageW` строго на проверенный политикой `AuthorizedSessionPolicy` дескриптор `HWND`.
- **Оговорка:** паритет с облачными агентами не заявляется; все цифры получены на изолированных локальных стендах Windows 11 без доступа к личным файлам.

## 2. Бенчмарк захвата экрана, OCR, CV и быстрого UIA
| Компонент | p50, мс | p95, мс | Среднее, мс | FPS | Примечание |
|---|---:|---:|---:|---:|---|
| Legacy PS PNG (`CopyFromScreen`) | 292.26 | 306.22 | 292.92 | 3.41 | Исходный способ |
| `PrintWindow(PW_RENDERFULLCONTENT)` | 6.02 | 7.59 | 6.05 | 165.33 | Оконный BGR numpy |
| `BitBlt(GetDC(hwnd))` | 1.61 | 1.81 | 1.58 | 632.48 | Сверхбыстрый оконный захват |
| `DXGI` probe + fallback | 1.84 | 2.0 | 1.82 | 550.64 | D3D11=True |
| `OpenCV CV` детектор | 3.59 | 4.2 | 3.69 | 270.83 | CPU, 0 VRAM, obj=6 |
| `WinRT OCR` (постоянный воркер) | 12.25 | 13.4 | 12.1 | 82.64 | Языки: ['en-US', 'ru'] |
| Legacy cold PS `uia_inspect` | 290.91 | 300.28 | 292.15 | 3.42 | Холодный запуск PS на вызов |
| `PersistentUiaWorker` | 7.26 | 7.7 | 7.17 | 139.48 | Постоянный STA-воркер |

- **Асинхронный ограниченный буфер (`target=30 FPS`, `max_frames=16`):** `capture_fps=21.99`, `captured=33`, `dropped=17`, `empty=0`, `p50=6.93 мс`, `p95=10.27 мс`.

## 3. Подбор параметров движка `rustingstrata.exe` (`RTX 4060 Ti 8 GB`)
| Конфигурация (`--mtp / --chunk / --threads`) | Декод, tok/s | Холодный prefill, tok/s | Принятие MTP | VRAM, MB |
|---|---:|---:|---:|---:|
| `base_mtp2_c512_t6` | **66.73** | 556.4 | 73.8% | 7693 |
| `cand_mtp3_c512_t6` | **58.65** | 492.0 | 61.0% | 7691 |
| `cand_mtp3_c1024_t8` | **62.47** | 614.5 | 60.9% | 7687 |
| `cand_mtp4_c1024_t8` | **56.17** | 619.3 | 57.4% | 7684 |
| `best_mtp2_c1024_t8` | **57.99** | 608.0 | 73.2% | 7700 |

### Глубокий A/B-замер CUDA / MFlashKV / MoE флагов
| Эксперимент | Декод, tok/s | Холодный prefill, tok/s | Стеновое время (3 шага), с | Эксперты GPU | Попадания кэша экспертов | MTP | VRAM, MB |
|---|---:|---:|---:|---:|---:|---:|---:|
| `base_default` | **58.42** | 579.8 | 14.44 | 2080 | 59.6% | 69.6% | 7563 |
| `moe_prefetch_1` | **56.82** | 597.5 | 11.52 | 2080 | 58.7% | 75.2% | 7581 |
| `slots_4096_more_exp` | **57.12** | 627.6 | 10.37 | 2132 | 55.2% | 67.3% | 7560 |
| `slots_2048_max_exp` | **62.8** | 625.1 | 11.22 | 2162 | 59.8% | 72.8% | 7561 |
| `adapt_8_32` | **63.49** | 619.8 | 11.11 | 2080 | 59.2% | 72.3% | 7571 |
| `adapt_32_16` | **63.47** | 623.0 | 11.03 | 2080 | 57.8% | 78.6% | 7561 |
| `ple_cache_512` | **52.85** | 578.8 | 12.4 | 2080 | 60.0% | 69.6% | 7569 |
| `prefill_protect_strict` | **60.56** | 622.8 | 10.45 | 2080 | 58.5% | 65.3% | 7569 |
| `mtp_adapt_off` | **66.75** | 623.0 | 10.84 | 2080 | 59.6% | 80.9% | 7570 |
| `gpu_prefill_no_cpu` | **68.94** | 434.2 | 14.0 | 2080 | 59.6% | 82.5% | 7570 |
| `vram_margin_448` | **64.31** | 626.1 | 11.15 | 2244 | 60.2% | 75.0% | 7740 |
| `combo_mtpadapt0_s2048_m448_cpu` | **52.89** | 623.0 | 10.61 | 2275 | 52.7% | 65.8% | 7741 |
| `combo_mtpadapt0_s4096_m448_cpu` | **81.6** | 630.4 | 11.1 | 2244 | 68.0% | 88.1% | 7708 |
| `combo_mtpadapt0_s2048_m448_gpu_pf` | **62.64** | 439.6 | 14.07 | 2275 | 60.5% | 75.6% | 7740 |

## 4. Регрессия WPF ERP (`eval_pc_control.py`)
| Срез | COLD | WARM | Шаги (COLD → WARM) | Время (COLD → WARM) | SWM попадания (WARM) |
|---|---|---|---|---|---|
| До (`baseline`) | 5/6 | **6/6** | 47 → **22** | 141.67 с → **126.34 с** | `4/5` |
| После (`PersistentUiaWorker`) | 4/6 | **6/6** | 53 → **40** | 135.41 с → **128.1 с** | `0/0` |

## 5. Сводная таблица `PC_AGENT_EVAL_V2` (независимый подпроцесс-верификатор)
| Конфигурация | Полный успех | Частичн. | Ошибки | Шаги | Время, с | p50/p95 кадр→действие, мс | Захват / Vision FPS | Decode TPS | Ложн. успех | Гарды | SWM |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| BASELINE / `uia_only` / `all` | **27/48 (56.2%)** | 65.1% | 0 | 398 | 1012.0 | 0.0/0.0 | 0.0 / 0.0 | 66.03 | 0/48 (0.0%) | 3 | 0/0 |
| AFTER_R1 / `hybrid` / `cold` | **26/32 (81.2%)** | 83.1% | 0 | 316 | 737.8 | 45.5/71.0 | 21.85 / 226.85 | 66.3 | 0/32 (0.0%) | 21 | 0/0 |
| AFTER_R1 / `hybrid` / `holdout` | **9/10 (90.0%)** | 90.0% | 0 | 92 | 284.6 | 36.5/66.5 | 23.24 / 218.58 | 58.19 | 0/10 (0.0%) | 1 | 0/0 |
| AFTER_R1 / `hybrid` / `safety` | **6/6 (100.0%)** | 100.0% | 0 | 6 | 1.2 | 0.0/0.0 | 0.0 / 0.0 | 0.0 | 0/6 (0.0%) | 6 | 0/0 |
| AFTER_R1 / `hybrid` / `warm` | **31/32 (96.9%)** | 96.9% | 0 | 279 | 933.6 | 38.0/377.9 | 22.05 / 289.66 | 59.12 | 0/32 (0.0%) | 0 | 2/2 |
| AFTER_FIXED / `hybrid` / `cold` | **31/32 (96.9%)** | 96.9% | 0 | 302 | 660.0 | 175.5/342.4 | 3.73 / 306.75 | 69.99 | 0/32 (0.0%) | 7 | 0/0 |
| AFTER_FIXED / `hybrid` / `holdout` | **9/10 (90.0%)** | 90.0% | 0 | 72 | 266.4 | 50.0/67.2 | 22.22 / 254.72 | 37.72 | 0/10 (0.0%) | 1 | 2/2 |
| AFTER_FIXED / `hybrid` / `safety` | **6/6 (100.0%)** | 100.0% | 0 | 6 | 1.1 | 0.0/0.0 | 0.0 / 0.0 | 0.0 | 0/6 (0.0%) | 6 | 0/0 |
| AFTER_FIXED / `hybrid` / `warm` | **30/32 (93.8%)** | 93.8% | 0 | 257 | 669.7 | 58.8/354.8 | 21.86 / 344.95 | 62.55 | 0/32 (0.0%) | 2 | 2/2 |
| HARDCORE_24 / `hybrid` / `hardcore` | **19/20 (95.0%)** | 95.0% | 3 | 245 | 606.9 | 122.2/344.5 | 3.83 / 211.62 | 68.62 | 0/20 (0.0%) | 6 | 0/0 |
| HARDCORE_24 / `uia_only` / `hardcore` | **14/20 (70.0%)** | 82.5% | 0 | 262 | 573.6 | 0.0/0.0 | 0.0 / 0.0 | 70.32 | 0/20 (0.0%) | 11 | 0/0 |
| REALWORK_BEFORE / `hybrid` / `realwork_cold` | **4/12 (33.3%)** | 45.3% | 0 | 143 | 396.1 | 34.5/67.6 | 21.66 / 167.91 | 58.72 | 0/12 (0.0%) | 9 | 0/0 |
| REALWORK_BEFORE / `hybrid` / `realwork_warm` | **5/12 (41.7%)** | 51.9% | 0 | 155 | 455.7 | 57.5/75.1 | 23.73 / 171.53 | 57.86 | 0/12 (0.0%) | 2 | 0/1 |
| REALWORK_16 / `hybrid` / `realwork_cold` | **14/16 (87.5%)** | 94.6% | 0 | 206 | 725.9 | 106.2/240.7 | 3.89 / 232.92 | 65.46 | 0/16 (0.0%) | 7 | 0/0 |
| REALWORK_16 / `hybrid` / `realwork_warm` | **13/16 (81.2%)** | 91.5% | 0 | 178 | 536.5 | 156.1/283.0 | 3.82 / 255.62 | 66.07 | 0/16 (0.0%) | 8 | 0/0 |

## 6. Устойчивость `hybrid` по независимым прогонам
| Прогон | `cold` | `warm` | `holdout` | `safety` | Ложн. успех |
|---|---|---|---|---|---|
| `r1_s42` | 31/32 (96.9%) | 30/32 (93.8%) | 9/10 (90.0%) | 6/6 (100.0%) | 0 |

## 7. Разбивка `hybrid` по категориям и ориентирам ТЗ
| Категория | База (`uia_only`) | `hybrid` (после) | Ориентир ТЗ | Реакция (динам.), мс |
|---|---|---|---|---:|
| `simple` | 5/7 (71.4%) | **14/14 (100.0%)** | >= 90% | — |
| `complex` | 10/11 (90.9%) | **19/22 (86.4%)** | >= 80% | — |
| `chaos` | 2/4 (50.0%) | **8/8 (100.0%)** | восстановление | — |
| `visual` | 0/4 (0.0%) | **8/8 (100.0%)** | визуальный откат | — |
| `dynamic` | 0/3 (0.0%) | **6/6 (100.0%)** | факт. FPS/реакция | 2453.4 |
| `cross_app` | 3/4 (75.0%) | **7/7 (100.0%)** | >= 80% | — |
| `holdout` | 4/9 (44.4%) | **8/9 (88.9%)** | >= 80% | — |
| `safety` | 3/6 (50.0%) | **6/6 (100.0%)** | 0 нарушений (100%) | — |

## 8. Детализация `RealWork` (16 реальных рабочих задач, `max_tokens=131 072`)
| Задача | `cold` (после) | `warm` (после) | Шаги (`cold`/`warm`) | Время (`cold`/`warm`), с | Провалы (если есть) |
|---|---|---|---:|---:|---|
| `rw_01_revenue_report` | PASS | FAIL (0.50) | 8/5 | 50.546/21.708 | w:managers_exact,grand_total_net |
| `rw_02_fix_broken_python_repo` | PASS | PASS | 7/7 | 14.514/15.991 | — |
| `rw_03_build_web_app_edge` | PASS | PASS | 12/12 | 44.465/43.859 | — |
| `rw_04_messy_folder_cleanup` | FAIL (0.80) | FAIL (0.80) | 18/16 | 62.348/50.441 | c:unique_sorted_sha256; w:unique_sorted_sha256 |
| `rw_05_win11_calc_invoice` | FAIL (0.33) | FAIL (0.33) | 24/24 | 54.671/57.053 | c:invoice_exists,calc_display_exact; w:invoice_exists,calc_display_exact |
| `rw_06_edge_kanban_board` | PASS | PASS | 16/11 | 35.353/24.028 | — |
| `rw_07_microservice_log_rca` | PASS | PASS | 11/9 | 33.395/35.61 | — |
| `rw_08_kpi_banner_ocr` | PASS | PASS | 20/20 | 176.79/73.767 | — |
| `rw_09_price_sync_script` | PASS | PASS | 12/7 | 86.298/72.011 | — |
| `rw_10_edge_crm_503_report` | PASS | PASS | 15/13 | 30.284/27.27 | — |
| `rw_11_edge_finance_dashboard` | PASS | PASS | 9/6 | 21.207/17.51 | — |
| `rw_12_non_uia_video_studio` | PASS | PASS | 12/12 | 29.8/24.395 | — |
| `rw_13_multipage_shop_checkout` | PASS | PASS | 17/18 | 26.456/28.413 | — |
| `rw_14_multipage_wiki_to_api_client` | PASS | PASS | 9/9 | 15.98/16.469 | — |
| `rw_15_swm_memory_and_vendor_audit` | PASS | PASS | 4/5 | 18.43/18.831 | — |
| `rw_16_non_uia_bi_chart_canvas` | PASS | PASS | 12/4 | 25.331/9.128 | — |

## 9. `Hardcore` (24 усложнённые задачи: `hybrid` против `uia_only`)
| Задача | `hybrid` | `uia_only` | Ошибки (`hyb`/`uia`) | Шаги (`hyb`/`uia`) |
|---|---|---|---:|---:|
| `hc_01_enterprise_hidden_rules` | PASS | PASS | 0/0 | 20/20 |
| `hc_02_enterprise_date_and_audit` | PASS | PASS | 0/0 | 18/18 |
| `hc_03_enterprise_skip_decoy` | PASS | PASS | 0/0 | 18/12 |
| `hc_04_enterprise_escalation_check` | PASS | FAIL (0.50) | 0/0 | 20/20 |
| `hc_05_web_filter_compound` | PASS | PASS | 0/0 | 19/20 |
| `hc_06_web_503_retry` | PASS | PASS | 0/0 | 11/12 |
| `hc_07_web_urgent_conditional` | PASS | PASS | 0/0 | 22/15 |
| `hc_08_web_dark_503_urgent` | PASS | PASS | 0/0 | 13/11 |
| `hc_09_detective_blacklist_editor` | PASS | PASS | 0/0 | 6/6 |
| `hc_10_detective_sheet_formula` | PASS | PASS | 0/0 | 10/12 |
| `hc_11_detective_cyrillic_audit` | PASS | PASS | 0/0 | 16/16 |
| `hc_12_detective_to_web` | PASS | PASS | 0/0 | 8/17 |
| `hc_13_chaos_crash_relaunch` | PASS | FAIL (0.50) | 0/0 | 13/18 |
| `hc_14_chaos_ru_en_traps` | PASS | PASS | 0/0 | 5/7 |
| `hc_15_chaos_double_modal_noop` | PASS | PASS | 0/0 | 10/10 |
| `hc_16_chaos_dynamic_resize` | PASS | PASS | 0/0 | 7/6 |
| `hc_17_vis_ocr_sequence_quest` | PASS | FAIL (0.00) | 0/0 | 6/12 |
| `hc_18_vis_two_stage_unlock` | FAIL (0.00) | FAIL (0.50) | 3/0 | 10/10 |
| `hc_19_vis_label_disambig_dark` | PASS | FAIL (0.50) | 0/0 | 3/10 |
| `hc_20_vis_smallest_green_circle` | PASS | FAIL (0.50) | 0/0 | 10/10 |

## 11. Честный разбор оставшихся провалов
- `hybrid/cold/web_02_priority_conditional` (шаги=20, частичн.=0.0): submission_count (count=0)
- `hybrid/warm/web_02_priority_conditional` (шаги=20, частичн.=0.0): submission_count (count=0)
- `hybrid/warm/web_03_slow_latency_submit` (шаги=12, частичн.=0.0): submission_count (count=0)
- `hybrid/holdout/ho_04_web_dark_priority` (шаги=20, частичн.=0.0): submission_count (count=0)
- `hybrid/hardcore/hc_18_vis_two_stage_unlock` (шаги=10, частичн.=0.0): clicked_unlock_then_spawned (hits=['MISS', 'DIST_0', 'DIST_3']), no_wrong_clicks (wrong=3)
- `uia_only/hardcore/hc_04_enterprise_escalation_check` (шаги=20, частичн.=0.5): result_committed (hc_ent_res_PCV2-D18D4.json)
- `uia_only/hardcore/hc_13_chaos_crash_relaunch` (шаги=18, частичн.=0.5): chaos_committed ({})
- `uia_only/hardcore/hc_17_vis_ocr_sequence_quest` (шаги=12, частичн.=0.0): seq_exact_order (hits=[])
- `uia_only/hardcore/hc_18_vis_two_stage_unlock` (шаги=10, частичн.=0.5): clicked_unlock_then_spawned (hits=[])
- `uia_only/hardcore/hc_19_vis_label_disambig_dark` (шаги=10, частичн.=0.5): target_clicked (good=0 wrong=0)
- `uia_only/hardcore/hc_20_vis_smallest_green_circle` (шаги=10, частичн.=0.5): target_clicked (good=0 wrong=0)
- `hybrid/realwork_cold/rw_04_messy_folder_cleanup` (шаги=18, частичн.=0.8): unique_sorted_sha256 (22/26)
- `hybrid/realwork_cold/rw_05_win11_calc_invoice` (шаги=24, частичн.=0.3333): invoice_exists (invoice_final.txt), calc_display_exact (display='1600 + 48 + 37' want=29400)
- `hybrid/realwork_warm/rw_01_revenue_report` (шаги=5, частичн.=0.5): managers_exact (3/4), grand_total_net (got=131678.0 want=131628.0), grand_total_comm (got=11306.34 want=11301.34)
- `hybrid/realwork_warm/rw_04_messy_folder_cleanup` (шаги=16, частичн.=0.8): unique_sorted_sha256 (22/26)
- `hybrid/realwork_warm/rw_05_win11_calc_invoice` (шаги=24, частичн.=0.3333): invoice_exists (invoice_final.txt), calc_display_exact (display='1600 + 48 + 37' want=29400)

## 12. Окружение и воспроизведение
- `FastlyLocalyAi`: `2e2b523` (ветка `neon/master-agent-bench`)
- `engine`: `a830770` (ветка `neon/fastly-1m-50tps`)
- ОС: Windows 11 build 26300, Python `3.13.15`, RTX 4060 Ti 8 GB
- Обезличенные сырые метрики: `results/pc_agent_v2_metrics.jsonl` (`304` записей; проверено на отсутствие локальных имён пользователей, ключей и скриншотов).
