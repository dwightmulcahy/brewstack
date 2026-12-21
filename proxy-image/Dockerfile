FROM golang:1.27.5-alpine@sha256:8a75a689dd0c842764e6df05ff6d8a06fd2c2824f3668352f747bef28e6b39fa AS build
WORKDIR /src
ENV GOTOOLCHAIN=local CGO_ENABLED=0
COPY go.mod go.sum ./
RUN go mod download && go mod verify
COPY cmd/ cmd/
RUN go build -mod=readonly -trimpath -o /out/caddy ./cmd/caddy \
 && go build -mod=readonly -trimpath -o /out/brewstack-probe ./cmd/probe

FROM scratch
COPY --from=build /out/caddy /usr/bin/caddy
COPY --from=build /out/brewstack-probe /usr/bin/brewstack-probe
USER 1000:1000
ENTRYPOINT ["/usr/bin/caddy"]
CMD ["run", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"]
