# gpu-arbiter: GPU priority by Kubernetes Leases (see README.md). Tests run in the build.
FROM golang:1.27.5-alpine@sha256:8a75a689dd0c842764e6df05ff6d8a06fd2c2824f3668352f747bef28e6b39fa AS build
WORKDIR /src
COPY go.mod *.go ./
RUN go vet ./... && go test -count=1 ./... && CGO_ENABLED=0 go build -trimpath -ldflags=-s -o /gpu-arbiter .

FROM gcr.io/distroless/static-debian12:nonroot@sha256:afa5c872c891853ca7fcf1f12c3edb23f7eeef36189728842dd51042ff57f7ab
COPY --from=build /gpu-arbiter /gpu-arbiter
USER 65532:65532
ENTRYPOINT ["/gpu-arbiter"]
