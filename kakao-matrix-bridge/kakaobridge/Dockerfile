# libhwang50/kakaobridge 를 소스에서 빌드하는 이미지.
# 업스트림 README 기준: Go 1.27 필요, `make build` (-tags goolm). GOTOOLCHAIN=auto 로 필요한 툴체인을 받아옵니다.
ARG GO_VERSION=1.25
FROM golang:${GO_VERSION}-alpine AS build
ARG KAKAOBRIDGE_REF=main
ENV GOTOOLCHAIN=auto
RUN apk add --no-cache git make build-base
WORKDIR /src
RUN git clone https://github.com/libhwang50/kakaobridge.git . \
 && git checkout "${KAKAOBRIDGE_REF}"
RUN make build
RUN mkdir /out \
 && f="$(find . -maxdepth 3 -type f -name kakaobridge -perm -u+x | head -n1)" \
 && test -n "$f" \
 && cp "$f" /out/kakaobridge

FROM alpine:3.21
RUN apk add --no-cache ca-certificates tzdata \
 && mkdir /data && chown 65532:65532 /data
COPY --from=build /out/kakaobridge /usr/bin/kakaobridge
USER 65532:65532
WORKDIR /data
VOLUME /data
ENTRYPOINT ["/usr/bin/kakaobridge"]
CMD ["--config", "/data/config.yaml"]
