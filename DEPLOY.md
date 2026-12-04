# Deployment (docker)

k3s는 2026-10-31에 비활성화되었다. 현재 배포 기준은 **devops 단일 노드의 docker compose**다.
(호스트: `devops` / `100.82.121.40`, 앱 포트: `34920`, host network)

## 레이아웃

| 경로 | 역할 |
| --- | --- |
| `/opt/sonagi-assets/docker-compose.yml` | compose 정의 (이 저장소의 `docker-compose.yml`) |
| `/srv/sonagi-assets/library` | 7.1GB 갤러리 라이브러리 → 컨테이너 `/app/data` |
| `/srv/sonagi-assets/asset_hub.db` | SQLite DB → 컨테이너 `/app/asset_hub.db` |

경로는 `ASSETS_LIBRARY_DIR`, `ASSETS_DB_FILE` 환경변수로 바꿀 수 있다.

## 인증 시크릿

인증 키는 저장소에 넣지 말고 `/opt/sonagi-assets/.env`에 설정한다. 키가 없으면
Compose가 기동을 거부한다.

```dotenv
ASSETS_API_KEY=<충분히 긴 무작위 비밀값>
```

키를 발급할 때 `openssl rand -hex 32` 등으로 충분한 무작위 값을 만든다. 브라우저는
`/login`에서 키를 입력해 12시간 HttpOnly·Secure 세션 쿠키를 받는다. 스크립트와
에이전트는 `X-Api-Key` 헤더를 보낸다. `<img>` 및 EventSource처럼 헤더를 지정할 수 없는
요청은 이미지(`/api/image/*`)와 `/canvas-stream`에 한해 `?token=`을 지원한다.
쿠키/헤더 인증은 계속 사용할 수 있다. CORS는 draw·assets origin과 로컬 개발 origin만
허용하며, PNA 응답 지원은 유지한다.

키 교체 시 새 키를 `.env`에 반영하고 컨테이너를 재시작한다. 이전 키를 가진 쿠키와
클라이언트 요청은 즉시 거부된다.

## 최초 준비

```bash
sudo mkdir -p /srv/sonagi-assets /opt/sonagi-assets
sudo install -m 644 docker-compose.yml /opt/sonagi-assets/docker-compose.yml

# asset_hub.db 는 file bind mount 다. 파일이 없으면 docker 가 디렉터리를 만들어 앱이 죽는다.
sudo test -f /srv/sonagi-assets/asset_hub.db || echo "asset_hub.db 를 먼저 배치하세요"
```

## 릴리즈와 배포

CI는 **이미지만 발행**한다. 배포는 이 문서의 수동 절차를 따른다.

| 트리거 | 산출물 |
| --- | --- |
| `main` push | 이미지 `:latest`, `:sha-<7>` |
| `fix·feat` 커밋 포함 | 위 + semantic-release 태그/노트, 이미지 `:<version>` |

2026-11-23 이전에는 릴리즈 워크플로가 `k8s/deployment.yaml`을 갱신하는 잡을
가지고 있었다. k3s를 내리면서(PR #55) 매니페스트가 사라졌지만 잡이 남아 매
릴리즈가 실패했다. 해당 잡은 제거했다.

## 배포 / 갱신

```bash
cd /opt/sonagi-assets
sudo docker compose pull            # :latest
sudo docker compose up -d
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:34920/   # 200
```

버전을 고정하려면 `ASSET_IMAGE_TAG`를 준다(롤백에도 같은 방법을 쓴다).

```bash
sudo ASSET_IMAGE_TAG=1.69.0 docker compose up -d
```

## 수집 잡 (구 CronJob 대체)

```bash
cd /opt/sonagi-assets
sudo docker compose --profile jobs run --rm harvest
```

## 왜 host network 인가

앱이 `34920`을 직접 열고, `draw.sonagi.space`(public origin)에서 오는 요청이
Private Network Access 프리플라이트를 통과해야 한다. 포트 매핑을 거치면
출발지/포트가 달라져 PNA·CORS 동작이 바뀐다.

## 모니터

Uptime Kuma `sonagi-assets UI (Internal)` → `http://100.82.121.40:34920/`,
timeout 10s, maxretries 3.

## 보안 패치 빌드 (2026-11-21)

베이스 이미지 OS 패키지를 올린 이미지를 따로 빌드해 배포한다.

```bash
# 소스 동기화 후 (data/, *.db 제외)
docker build -t ghcr.io/mindulle/sonagi-assets:1.16.6-security .
# devops /opt/sonagi-assets/.env
ASSET_IMAGE_TAG=1.16.6-security
docker compose up -d
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:34920/
```

- 결과: Trivy critical 34 → 8 (no-fix 잔여), high 712 → 349
- 이미지는 로컬 태그로만 존재한다. 레지스트리에 올리려면 별도 push 필요.

## Reference Hub 볼륨 및 썸네일 백업 (ASSET-26)

| 경로 / 변수 | 역할 |
| --- | --- |
| `REFERENCES_DIR` (기본 `/srv/sonagi-assets/references`) | Reference 커버·교안 480px 썸네일 저장 경로 (`/app/references` 마운트 권장) |
| `/api/ref/image/*` | 인증 세션 쿠키 또는 `?token=`으로 서빙 |

### 스키마 마이그레이션 및 격리 검증 (호스트 실행)

```bash
# 1. 운영 DB 백업
cp /srv/sonagi-assets/asset_hub.db /srv/sonagi-assets/asset_hub.db.bak.$(date +%Y%m%d-%H%M)

# 2. 멱등 스키마 마이그레이션 (items 테이블 무변경)
python3 scripts/migrate_reference_schema.py --db /srv/sonagi-assets/asset_hub.db

# 3. 납품 격리 가드 확인
python3 scripts/check_reference_isolation.py
```

### 썸네일 백업

```bash
rsync -a --delete /srv/sonagi-assets/references/ /home/ubuntu/backups/sonagi-assets-references/
```
