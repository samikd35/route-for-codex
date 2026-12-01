package main

import (
	"context"
	"encoding/json"
	"maps"
	"net/http"
	"os/exec"
	"regexp"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

// Data requests take one immutable snapshot. Only the owner of the separate private
// control socket can publish a replacement key and its eligible catalogs.
type dispatcher struct {
	active atomic.Pointer[gateway]
	update sync.Mutex
}

func (d *dispatcher) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	g := d.active.Load()
	version := requestVersion(r)
	catalog := r.Method == "GET" && r.URL.Path == "/v1/models"
	if _, known := g.config.Catalogs[version]; !known && len(g.config.CatalogCommand) > 0 &&
		(catalog || r.Method == "POST") && validVersion.MatchString(version) &&
		g.routeEnabled() && g.authorized(r, true) {
		g = d.refresh(r.Context(), version)
	}
	g.ServeHTTP(w, r)
}

var validVersion = regexp.MustCompile(`^[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}$`)

func requestVersion(r *http.Request) string {
	if r.Method == http.MethodGet && r.URL.Path == "/v1/models" {
		version, _, _ := strings.Cut(r.URL.Query().Get("client_version"), "-")
		return version
	}
	if value := r.Header.Get("Version"); value != "" {
		version, _, _ := strings.Cut(value, "-")
		return version
	}

	// Stock Codex custom providers omit Version on Responses requests. Codex
	// includes its own version in the first product in User-Agent.
	product, value, _ := strings.Cut(r.UserAgent(), "/")
	if product == "" || (!strings.HasPrefix(strings.ToLower(product), "codex") && product != r.Header.Get("Originator")) {
		return ""
	}
	value, _, _ = strings.Cut(value, " ")
	version, _, _ := strings.Cut(value, "-")
	if validVersion.MatchString(version) {
		return version
	}
	return ""
}

// Discover metadata only from installed Codex programs. The helper receives a
// version, never the API key, prompt, native credentials, or request headers.
func (d *dispatcher) refresh(ctx context.Context, version string) *gateway {
	d.update.Lock()
	defer d.update.Unlock()
	current := d.active.Load()
	cfg := current.config
	if _, known := cfg.Catalogs[version]; known || len(cfg.CatalogCommand) == 0 || !current.routeEnabled() {
		return current
	}
	ctx, cancel := context.WithTimeout(ctx, 40*time.Second)
	defer cancel()
	args := append([]string{}, cfg.CatalogCommand[1:]...)
	command := exec.CommandContext(ctx, cfg.CatalogCommand[0], append(args, "--client-version", version)...)
	data, err := command.Output()
	var rows []modelRow
	if err != nil || len(data) > catalogLimit || json.Unmarshal(data, &rows) != nil || rows == nil {
		return current
	}
	cfg.Catalogs = maps.Clone(cfg.Catalogs)
	cfg.Catalogs[version] = rows
	next, err := newGateway(cfg)
	if err != nil {
		return current
	}
	next.routingState = current.routingState
	d.active.Store(next)
	return next
}

func (d *dispatcher) control(w http.ResponseWriter, r *http.Request) {
	if r.Method != "POST" || (r.URL.Path != "/replace" && r.URL.Path != "/configure") {
		reject(w, 404, "Unsupported control operation")
		return
	}
	dec := json.NewDecoder(http.MaxBytesReader(w, r.Body, catalogLimit))
	dec.DisallowUnknownFields()
	d.update.Lock()
	defer d.update.Unlock()
	current := d.active.Load()
	cfg := current.config
	if r.URL.Path == "/configure" {
		var proposed config
		if dec.Decode(&proposed) != nil {
			reject(w, 400, "Invalid gateway configuration")
			return
		}
		if !cfg.Loopback || !proposed.Loopback || cfg.Socket != proposed.Socket || cfg.Lease != proposed.Lease ||
			cfg.NativeAuthFile != proposed.NativeAuthFile || cfg.RelayAdmin != proposed.RelayAdmin ||
			cfg.NativeURL != proposed.NativeURL || cfg.RouteURL != proposed.RouteURL {
			reject(w, 409, "Gateway belongs to another connection")
			return
		}
		cfg = proposed
	} else {
		var update struct {
			RouteKey string
			Catalogs map[string][]modelRow
		}
		if dec.Decode(&update) != nil {
			reject(w, 400, "Invalid replacement credential or catalogs")
			return
		}
		cfg.RouteKey = update.RouteKey
		cfg.Catalogs = update.Catalogs
	}
	next, err := newGateway(cfg)
	if err != nil {
		reject(w, 400, "Invalid replacement configuration")
		return
	}
	next.routingState = current.routingState
	d.active.Store(next)
	w.WriteHeader(204)
}
