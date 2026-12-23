// Package auspextrace is the trace helper for Auspex's conform stage. Copy this file into the project.
//
// Call Step at each point in the code that matches a spec action, right after the change takes
// effect and inside the lock that guards it:
//
//	auspextrace.Step("Grant", map[string]any{"w": worker}, map[string]any{"holder": worker, "token": tok})
//
// It does nothing unless AUSPEX_TRACE names a file or AUSPEX_TRACE_DIR a folder. Tests start each
// history with NewTrace(t.Name()); don't use t.Parallel in tests that trace. Log a set with SetOf.
// Format 1: see FORMAT.md beside the helpers. Go 1.21 or newer, standard library only.
package auspextrace

import (
	"bytes"
	"cmp"
	"encoding/json"
	"fmt"
	"math"
	"os"
	"path/filepath"
	"reflect"
	"regexp"
	"slices"
	"strings"
	"sync"
)

var (
	mu      sync.Mutex
	current string
	used    = map[string]bool{}
	unsafe  = regexp.MustCompile(`[^A-Za-z0-9_.-]+`)
)

type header struct {
	Version int    `json:"auspex_trace"`
	Helper  string `json:"helper"`
	Name    string `json:"name"`
	Run     string `json:"run"`
}

type line struct {
	Action string         `json:"action"`
	Args   map[string]any `json:"args"`
	Vars   map[string]any `json:"vars"`
}

// NewTrace starts a fresh trace file named after name in AUSPEX_TRACE_DIR and returns its path,
// or "" when that isn't set.
func NewTrace(name string) string {
	mu.Lock()
	defer mu.Unlock()
	folder := os.Getenv("AUSPEX_TRACE_DIR")
	if folder == "" {
		current = ""
		return ""
	}
	safe := strings.Trim(unsafe.ReplaceAllString(name, "_"), "._")
	if safe == "" {
		safe = "trace"
	}
	unique := safe
	for n := 2; used[unique]; n++ {
		unique = fmt.Sprintf("%s-%d", safe, n)
	}
	used[unique] = true
	must(os.MkdirAll(folder, 0o755))
	current = filepath.Join(folder, unique+".ndjson")
	must(os.WriteFile(current, encode(newHeader(name)), 0o644))
	return current
}

// Step logs one spec action. args are its parameters by the spec's names; vars are the spec
// variables the code can see after the step.
func Step(action string, args, vars map[string]any) {
	mu.Lock()
	defer mu.Unlock()
	path := current
	if path == "" {
		path = os.Getenv("AUSPEX_TRACE")
	}
	if path == "" {
		return
	}
	if args == nil {
		args = map[string]any{}
	}
	if vars == nil {
		vars = map[string]any{}
	}
	check(reflect.ValueOf(args))
	check(reflect.ValueOf(vars))
	f, err := os.OpenFile(path, os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o644)
	must(err)
	defer f.Close()
	info, err := f.Stat()
	must(err)
	out := encode(line{action, args, vars})
	if info.Size() == 0 {
		out = append(encode(newHeader("")), out...)
	}
	_, err = f.Write(out)
	must(err)
}

// SetOf turns the keys of a map used as a set into the sorted list the format asks for.
func SetOf[K cmp.Ordered, V any](m map[K]V) []K {
	out := make([]K, 0, len(m))
	for k := range m {
		out = append(out, k)
	}
	slices.Sort(out)
	return out
}

func newHeader(name string) header {
	return header{1, "go", name, os.Getenv("AUSPEX_TRACE_RUN")}
}

func encode(v any) []byte {
	var b bytes.Buffer
	e := json.NewEncoder(&b)
	e.SetEscapeHTML(false)
	must(e.Encode(v))
	return b.Bytes()
}

// check refuses nulls and fractions, which TLA+ doesn't have. A nil slice would be written as null.
func check(v reflect.Value) {
	switch v.Kind() {
	case reflect.Invalid:
		panic("auspextrace: can't write nil: use a string")
	case reflect.Interface, reflect.Pointer:
		check(v.Elem())
	case reflect.Float32, reflect.Float64:
		if v.Float() != math.Trunc(v.Float()) {
			panic(fmt.Sprintf("auspextrace: can't write %v: use a whole number", v))
		}
	case reflect.Map:
		for _, k := range v.MapKeys() {
			check(v.MapIndex(k))
		}
	case reflect.Slice, reflect.Array:
		if v.Kind() == reflect.Slice && v.IsNil() {
			panic("auspextrace: can't write a nil slice: use an empty one")
		}
		for i := 0; i < v.Len(); i++ {
			check(v.Index(i))
		}
	}
}

func must(err error) {
	if err != nil {
		panic("auspextrace: " + err.Error())
	}
}
