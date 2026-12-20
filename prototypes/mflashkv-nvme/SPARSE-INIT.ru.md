# Fresh scratch: подтверждённый FSCTL_SET_SPARSE до IOCP

**Source-only продолжение [Fastly PR #3](https://github.com/ymiletsgo-design/FastlyLocalyAi/pull/3), не установленный движок.** Поверх закреплённого upstream `aaa67e5` применяются последовательно `mflashkv-completion-proof.patch`, `mflashkv-reuse-io-scratch.patch`, `mflashkv-cancel-drain.patch`, затем этот `mflashkv-sparse-create.patch`. Сохраняются соседние лицензии. Uses RustingStrata by Vasyl Trefilov; MFlashKV attribution remains in the adjacent MIT notice.

## Почему нельзя считать прежний вызов разреженным файлом

Старый `OPEN_ALWAYS` мог открыть уже существующий scratch, а `DeviceIoControl(FSCTL_SET_SPARSE)` запускался на overlapped handle без собственного `OVERLAPPED`; результат игнорировался перед увеличением длины. Новый режим создания принимает обычный абсолютный путь диска и ненулевую точную ёмкость, открывает только **CREATE_NEW**, не даёт разделить запись/удаление и не перепривязывает имя. `OPEN_EXISTING` остаётся отдельной операцией и не меняет sparse/длину. Имя по умолчанию содержит PID/время/порядковый номер, но уникальность всё равно доказывает OS CREATE_NEW.

Один и тот же file handle используется от создания до IOCP. До ассоциации с completion port операция FSCTL владеет личным событием и `OVERLAPPED`. Продолжаем только после успешного завершения, фактически прочитанного атрибута sparse, выставления **и сверки** точной логической длины. Сбой, коллизия имени, short size или недоступный sparse не создают готовый backing store и возвращают исходный Win32 код.

Неуспешный wait отменяет **только** эту настройку. Ожидание `ERROR_NOT_FOUND` не освобождает память; поздний успех не превращает уже отказавший open в успешный. Если итог неизвестен после двух окон отмены, file/event/OVERLAPPED сохраняются до рестарта, новые выдачи блокируются. Код не удаляет и не перезаписывает существующий файл. Даже неудачно созданный собственный файл может остаться; для новой попытки выберите другое имя в своём испытательном каталоге. При явном `STRATA_MFLASHKV_PATH` каталог должен уже существовать; имя самого файла — ещё нет. Буква диска и sparse-атрибут сами по себе не подтверждают NVMe и не заменяют реальный замер.

## Видимый отказ

В C ABI `mflashkv_file_open` сохраняет Win32 причину при cleanup, а `drain_writes` возвращает фоновую ошибку из #3. Rust-вход получает её как `MFlashKvDrainError`; reset/truncate и успешное завершение прямого GPU-запроса проводят барьер файловых записей, а не теряют его статус. OpenAI-style SSE получает `mflashkv_io_error` без успешного терминального ответа, даже если успел передать часть текста. Синхронизация в конце запроса нужна для корректности и может повлиять на измерение времени.

## Проверка и граница

Скрипт `python3 -B mflashkv-wincuda/tests/run_iocp_host_fixture.py` компилирует **фактический** низкоуровневый C ABI с детерминированным Win32-заменителем. Он проверяет прежний IOCP teardown и новый `create_file=1`: inline/pending успех, конфликт существующего имени, неправильную длину/путь, отсутствие sparse-атрибута, отказ увеличения, ERROR_NOT_FOUND с поздним успехом, ошибку wait и карантин. Это не настоящие Windows-операции. Rust связку сверяем по точным исходникам, не выдаём её за скомпилированный Windows/CUDA-прогон.

Минимальная нативная приёмка после разрешения: собрать совпадающие Rust+DLL; отдельный процесс и маленький свежий файл в согласованном каталоге NVMe; проверить флаг sparse, логическую и выделенную ёмкость, сохранность заранее существующего файла, успешный read/write round-trip; затем реально наблюдать pending FSCTL/IOCP и адресную отмену, проверить освобождение и quarantine/ошибку в C ABI и SSE. Только после этого пробовать длинный cold/warm с [протоколом #1](https://github.com/ymiletsgo-design/FastlyLocalyAi/pull/1). Здесь нет измерения прироста tok/s или 1M на ПК.

Первичные Win32 контракты: [DeviceIoControl и OVERLAPPED](https://learn.microsoft.com/en-us/windows/win32/api/ioapiset/nf-ioapiset-deviceiocontrol), [FSCTL_SET_SPARSE](https://learn.microsoft.com/en-us/windows/win32/api/winioctl/ni-winioctl-fsctl_set_sparse), [CREATE_NEW](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-createfilew), [CancelIoEx](https://learn.microsoft.com/en-us/windows/win32/fileio/cancelioex-func).
