# libhwang50/kakaobridge 를 소스에서 빌드하는 이미지.
# 업스트림 README 기준: Go 1.27 필요. GOTOOLCHAIN=auto 로 필요한 툴체인을 받아옵니다.
ARG GO_VERSION=1.25
FROM golang:${GO_VERSION}-alpine AS build
ARG KAKAOBRIDGE_REF=6cc4fce
ENV GOTOOLCHAIN=auto
# 업스트림 Makefile 의 기본 임시 폴더(/dev/shm)는 빌드 컨테이너에서 64MB 라 "no space left on device" 가
# 나므로, 디스크 쪽 폴더로 지정한다.
ENV GOTMPDIR=/gotmp
RUN mkdir -p /gotmp
RUN apk add --no-cache git make build-base
WORKDIR /src
RUN git clone https://github.com/libhwang50/kakaobridge.git . \
 && git checkout "${KAKAOBRIDGE_REF}"
# cgo(sqlite) 필요, -tags goolm 은 순수 Go olm 사용.
# `make build` 는 `go build ./...` 라 컴파일만 하고 실행 파일을 만들지 않으므로 직접 빌드한다(업스트림 Dockerfile 과 동일).
RUN mkdir -p /out \
 && go build -tags goolm -trimpath -ldflags "-s -w" -o /out/kakaobridge ./cmd/kakaobridge

FROM alpine:3.21
RUN apk add --no-cache ca-certificates tzdata \
 && mkdir /data && chown 65532:65532 /data
COPY --from=build /out/kakaobridge /usr/bin/kakaobridge
USER 65532:65532
WORKDIR /data
VOLUME /data
ENTRYPOINT ["/usr/bin/kakaobridge"]
CMD ["--config", "/data/config.yaml"]
