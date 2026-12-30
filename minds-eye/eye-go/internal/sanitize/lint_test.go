package sanitize

// The lint of EC-03: under internal/ui, code that draws must not use a client string (stemd.Text,
// stemd.Name) except through sanitize or vt. It type-checks from source with the standard library
// only, so it needs no network and no golang.org/x/tools.
//
// What draws: every View method, every function marked or named by an //eye:draws comment, and
// every function under the linted tree that one of those refers to.
//
// Inside drawing code a client string may be: passed to sanitize or vt; compared, measured with
// len, switched on or used as a map key; or moved to another place typed as a client string (a
// variable, a field, a return value, a parameter of a linted function). Anything else, a
// conversion to string or a call to fmt included, is a finding.
//
// It does not follow a value converted to a plain string outside drawing code (in Update, say).

import (
	"fmt"
	"go/ast"
	"go/build"
	"go/parser"
	"go/token"
	"go/types"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
	"testing"
)

const (
	modulePath = "galaxy-brain.invalid/minds-eye/eye-go"
	moduleRoot = "../.."
	drawsMark  = "//eye:draws"
)

type lintPkg struct {
	files []*ast.File
	info  *types.Info
}

// The standard library and vendor/ are the same for every lint of this run, and are most of the work:
// they are read once.
var (
	depsFset = token.NewFileSet()
	deps     = map[string]*types.Package{}
)

// loader is a types.ImporterFrom over GOROOT, vendor/ and the module's own tree. Function bodies
// are checked only for packages under lintRoot.
type loader struct {
	ctxt     build.Context
	fset     *token.FileSet
	root     string
	lintRoot string
	done     map[string]*types.Package
	linted   []lintPkg
}

func (l *loader) Import(path string) (*types.Package, error) { return l.ImportFrom(path, "", 0) }

func (l *loader) ImportFrom(path, from string, _ types.ImportMode) (*types.Package, error) {
	if path == "unsafe" {
		return types.Unsafe, nil
	}
	goroot := filepath.Join(l.ctxt.GOROOT, "src")
	var dir string
	switch {
	case path == modulePath || strings.HasPrefix(path, modulePath+"/"):
		dir = filepath.Join(l.root, strings.TrimPrefix(path, modulePath))
	case strings.HasPrefix(from, goroot) && isDir(filepath.Join(goroot, "vendor", path)):
		dir = filepath.Join(goroot, "vendor", path)
	case isDir(filepath.Join(goroot, path)):
		dir = filepath.Join(goroot, path)
	default:
		dir = filepath.Join(l.root, "vendor", path)
	}
	return l.load(path, dir)
}

func isDir(p string) bool {
	st, err := os.Stat(p)
	return err == nil && st.IsDir()
}

func within(dir, root string) bool {
	return dir == root || strings.HasPrefix(dir, root+string(filepath.Separator))
}

func (l *loader) load(path, dir string) (*types.Package, error) {
	done := l.done
	if !within(dir, l.root) || within(dir, filepath.Join(l.root, "vendor")) {
		done = deps
	}
	if p, ok := done[dir]; ok {
		return p, nil
	}
	bp, err := l.ctxt.ImportDir(dir, 0)
	if err != nil {
		return nil, fmt.Errorf("%s: %w", path, err)
	}
	lint := within(dir, l.lintRoot)
	var files []*ast.File
	for _, name := range bp.GoFiles {
		f, err := parser.ParseFile(l.fset, filepath.Join(dir, name), nil, parser.ParseComments|parser.SkipObjectResolution)
		if err != nil {
			return nil, err
		}
		files = append(files, f)
	}
	info := &types.Info{
		Types: map[ast.Expr]types.TypeAndValue{},
		Defs:  map[*ast.Ident]types.Object{},
		Uses:  map[*ast.Ident]types.Object{},
	}
	conf := types.Config{Importer: l, IgnoreFuncBodies: !lint}
	pkg, err := conf.Check(path, l.fset, files, info)
	if err != nil {
		return nil, fmt.Errorf("%s: %w", path, err)
	}
	done[dir] = pkg
	if lint {
		l.linted = append(l.linted, lintPkg{files, info})
	}
	return pkg, nil
}

// lint returns one finding per raw use under dir, as "file:line: message". A dir that does not
// exist, or holds no Go, has no findings.
func lint(dir string, tags ...string) ([]string, error) {
	root, err := filepath.Abs(moduleRoot)
	if err != nil {
		return nil, err
	}
	lintRoot, err := filepath.Abs(dir)
	if err != nil {
		return nil, err
	}
	if !isDir(lintRoot) {
		return nil, nil
	}
	l := &loader{ctxt: build.Default, fset: depsFset, root: root, lintRoot: lintRoot, done: map[string]*types.Package{}}
	l.ctxt.CgoEnabled = false
	l.ctxt.BuildTags = tags

	err = filepath.WalkDir(lintRoot, func(p string, d fs.DirEntry, err error) error {
		if err != nil || !d.IsDir() {
			return err
		}
		if p != lintRoot && d.Name() == "testdata" {
			return filepath.SkipDir
		}
		bp, err := l.ctxt.ImportDir(p, 0)
		if _, none := err.(*build.NoGoError); none || (err == nil && len(bp.GoFiles) == 0) {
			return nil
		}
		if err != nil {
			return err
		}
		rel, err := filepath.Rel(root, p)
		if err != nil {
			return err
		}
		_, err = l.load(modulePath+"/"+filepath.ToSlash(rel), p)
		return err
	})
	if err != nil {
		return nil, err
	}

	type fn struct {
		decl *ast.FuncDecl
		info *types.Info
	}
	funcs := map[*types.Func]fn{}
	var queue []*types.Func
	for _, p := range l.linted {
		named := map[string]bool{}
		for _, f := range p.files {
			for _, group := range f.Comments {
				for _, c := range group.List {
					if rest, ok := strings.CutPrefix(c.Text, drawsMark); ok {
						for _, n := range strings.FieldsFunc(rest, func(r rune) bool { return r == ' ' || r == ',' }) {
							named[n] = true
						}
					}
				}
			}
		}
		for _, f := range p.files {
			for _, d := range f.Decls {
				decl, ok := d.(*ast.FuncDecl)
				if !ok || decl.Body == nil {
					continue
				}
				obj := p.info.Defs[decl.Name].(*types.Func)
				funcs[obj] = fn{decl, p.info}
				marked := false
				if decl.Doc != nil {
					for _, c := range decl.Doc.List {
						marked = marked || strings.HasPrefix(c.Text, drawsMark)
					}
				}
				if marked || named[decl.Name.Name] || (decl.Recv != nil && decl.Name.Name == "View") {
					queue = append(queue, obj)
				}
			}
		}
	}

	var findings []string
	seen := map[*types.Func]bool{}
	for len(queue) > 0 {
		obj := queue[0]
		queue = queue[1:]
		f, ok := funcs[obj]
		if !ok || seen[obj] {
			continue
		}
		seen[obj] = true
		c := &checker{info: f.info, linted: func(o *types.Func) bool { _, ok := funcs[o]; return ok }}
		ast.Inspect(f.decl.Body, func(n ast.Node) bool {
			if n == nil {
				c.stack = c.stack[:len(c.stack)-1]
				return true
			}
			if call, ok := n.(*ast.CallExpr); ok && c.cleans(call) {
				return false
			}
			if id, ok := n.(*ast.Ident); ok {
				if used, ok := c.info.Uses[id].(*types.Func); ok {
					queue = append(queue, used.Origin())
				}
			}
			if e, ok := n.(ast.Expr); ok {
				if msg := c.check(e, f.decl); msg != "" {
					pos := l.fset.Position(e.Pos())
					rel, err := filepath.Rel(root, pos.Filename)
					if err != nil {
						rel = pos.Filename
					}
					findings = append(findings, fmt.Sprintf("%s:%d: %s", filepath.ToSlash(rel), pos.Line, msg))
				}
			}
			c.stack = append(c.stack, n)
			return true
		})
	}
	sort.Strings(findings)
	return findings, nil
}

// isClient reports whether t is one of the client's string types.
func isClient(t types.Type) bool {
	n, ok := types.Unalias(t).(*types.Named)
	if !ok || n.Obj().Pkg() == nil || n.Obj().Pkg().Name() != "stemd" {
		return false
	}
	return n.Obj().Name() == "Text" || n.Obj().Name() == "Name"
}

// holdsClient reports whether a value of type t carries a client string anywhere inside it.
func holdsClient(t types.Type, seen map[types.Type]bool) bool {
	if isClient(t) {
		return true
	}
	if seen[t] {
		return false
	}
	seen[t] = true
	switch u := t.Underlying().(type) {
	case *types.Pointer:
		return holdsClient(u.Elem(), seen)
	case *types.Slice:
		return holdsClient(u.Elem(), seen)
	case *types.Array:
		return holdsClient(u.Elem(), seen)
	case *types.Map:
		return holdsClient(u.Key(), seen) || holdsClient(u.Elem(), seen)
	case *types.Struct:
		for i := range u.NumFields() {
			if holdsClient(u.Field(i).Type(), seen) {
				return true
			}
		}
	}
	return false
}

type checker struct {
	info   *types.Info
	linted func(*types.Func) bool
	stack  []ast.Node
}

func (c *checker) callee(call *ast.CallExpr) types.Object {
	fun := ast.Unparen(call.Fun)
	switch x := fun.(type) {
	case *ast.IndexExpr:
		fun = x.X
	case *ast.IndexListExpr:
		fun = x.X
	}
	switch x := fun.(type) {
	case *ast.Ident:
		return c.info.Uses[x]
	case *ast.SelectorExpr:
		return c.info.Uses[x.Sel]
	}
	return nil
}

// cleans reports a call into sanitize or vt, whose arguments are allowed to be raw.
func (c *checker) cleans(call *ast.CallExpr) bool {
	f, ok := c.callee(call).(*types.Func)
	if !ok || f.Pkg() == nil {
		return false
	}
	return f.Pkg().Path() == modulePath+"/internal/sanitize" || f.Pkg().Path() == modulePath+"/internal/vt"
}

func (c *checker) typeOf(e ast.Expr) types.Type {
	if tv, ok := c.info.Types[e]; ok {
		return tv.Type
	}
	if id, ok := e.(*ast.Ident); ok {
		if o := c.info.ObjectOf(id); o != nil {
			return o.Type()
		}
	}
	return nil
}

func (c *checker) check(e ast.Expr, decl *ast.FuncDecl) string {
	tv, ok := c.info.Types[e]
	if !ok || !tv.IsValue() || tv.Value != nil || len(c.stack) == 0 {
		return ""
	}
	parent := c.stack[len(c.stack)-1]
	if !isClient(tv.Type) {
		// A struct or slice of client strings may be passed around, but not into an
		// interface, where fmt would print it raw.
		if call, ok := parent.(*ast.CallExpr); ok && holdsClient(tv.Type, map[types.Type]bool{}) {
			if p := c.param(call, e); p != nil && types.IsInterface(p) {
				return "value holding client strings passed as " + p.String()
			}
		}
		return ""
	}
	if c.allowed(e, parent, decl) {
		return ""
	}
	return "raw " + types.Unalias(tv.Type).(*types.Named).Obj().Name() + " drawn without sanitize or vt"
}

// param is the type call's parameter has for argument arg, or nil if arg is not an argument.
func (c *checker) param(call *ast.CallExpr, arg ast.Expr) types.Type {
	t := c.typeOf(call.Fun)
	if t == nil {
		return nil
	}
	sig, ok := t.Underlying().(*types.Signature)
	if !ok {
		return nil
	}
	for i, a := range call.Args {
		if a != arg {
			continue
		}
		last := sig.Params().Len() - 1
		if sig.Variadic() && i >= last && !call.Ellipsis.IsValid() {
			if s, ok := sig.Params().At(last).Type().Underlying().(*types.Slice); ok {
				return s.Elem()
			}
		}
		if i <= last {
			return sig.Params().At(i).Type()
		}
	}
	return nil
}

func (c *checker) allowed(e ast.Expr, parent ast.Node, decl *ast.FuncDecl) bool {
	client := func(x ast.Expr) bool { t := c.typeOf(x); return t != nil && isClient(t) }
	switch p := parent.(type) {
	case *ast.ParenExpr:
		return true // checked at the parent
	case *ast.SliceExpr:
		return true // still a client string, or an index; a string's slice is checked at the parent
	case *ast.BinaryExpr:
		return true // a comparison is harmless; a concatenation is checked at the parent
	case *ast.SwitchStmt, *ast.CaseClause:
		return true
	case *ast.IndexExpr:
		_, isMap := c.typeOf(p.X).Underlying().(*types.Map)
		return isMap && p.Index == e
	case *ast.CallExpr:
		if c.info.Types[p.Fun].IsType() {
			return client(p)
		}
		switch f := c.callee(p).(type) {
		case *types.Builtin:
			switch f.Name() {
			case "len", "delete":
				return true
			case "append":
				t := c.param(p, e)
				return t != nil && isClient(t)
			}
		case *types.Func:
			// The declared parameter, so a generic helper cannot launder the type.
			if c.linted(f.Origin()) {
				t := c.param(p, e)
				declared := f.Origin().Type().(*types.Signature).Params()
				for i, a := range p.Args {
					if a == e && i < declared.Len() {
						d := declared.At(i).Type()
						if s, ok := d.(*types.Slice); ok {
							d = s.Elem()
						}
						return t != nil && isClient(t) && isClient(d)
					}
				}
				return t != nil && isClient(t)
			}
		}
		return false
	case *ast.AssignStmt:
		for _, l := range p.Lhs {
			if l == e {
				return true
			}
		}
		for i, r := range p.Rhs {
			if r == e && i < len(p.Lhs) {
				id, blank := p.Lhs[i].(*ast.Ident)
				return (blank && id.Name == "_") || client(p.Lhs[i])
			}
		}
	case *ast.ValueSpec:
		for i, v := range p.Values {
			if v == e && i < len(p.Names) {
				return client(p.Names[i])
			}
		}
	case *ast.KeyValueExpr:
		if len(c.stack) < 2 {
			return false
		}
		lit, ok := c.stack[len(c.stack)-2].(*ast.CompositeLit)
		if !ok {
			return false
		}
		switch u := c.typeOf(lit).Underlying().(type) {
		case *types.Struct:
			id, ok := p.Key.(*ast.Ident)
			return ok && p.Value == e && isClient(c.info.Uses[id].Type())
		case *types.Map:
			if p.Key == e {
				return isClient(u.Key())
			}
			return isClient(u.Elem())
		case *types.Slice:
			return isClient(u.Elem())
		case *types.Array:
			return isClient(u.Elem())
		}
	case *ast.CompositeLit:
		switch u := c.typeOf(p).Underlying().(type) {
		case *types.Slice:
			return isClient(u.Elem())
		case *types.Array:
			return isClient(u.Elem())
		case *types.Struct:
			for i, el := range p.Elts {
				if el == e {
					return isClient(u.Field(i).Type())
				}
			}
		}
	case *ast.ReturnStmt:
		sig := c.info.Defs[decl.Name].Type().(*types.Signature)
		for i := len(c.stack) - 1; i >= 0; i-- {
			if lit, ok := c.stack[i].(*ast.FuncLit); ok {
				sig = c.typeOf(lit).(*types.Signature)
				break
			}
		}
		for i, r := range p.Results {
			if r == e && i < sig.Results().Len() {
				return isClient(sig.Results().At(i).Type())
			}
		}
	}
	return false
}

func TestLintUI(t *testing.T) {
	for _, tags := range [][]string{nil, {"readonly"}} {
		findings, err := lint(filepath.Join(moduleRoot, "internal", "ui"), tags...)
		if err != nil {
			t.Fatalf("tags %v: %v", tags, err)
		}
		for _, f := range findings {
			t.Errorf("tags %v: %s", tags, f)
		}
	}
}

// The scratch views prove the lint: each line of raw/ marked "// want" is a finding and no other
// line is, and clean/ has none.
func TestLintScratchViews(t *testing.T) {
	for _, name := range []string{"raw", "clean"} {
		dir := filepath.Join("testdata", "lint", name)
		findings, err := lint(dir)
		if err != nil {
			t.Fatal(err)
		}
		src, err := os.ReadFile(filepath.Join(dir, "view.go"))
		if err != nil {
			t.Fatal(err)
		}
		want := map[string]bool{}
		for i, line := range strings.Split(string(src), "\n") {
			if strings.Contains(line, "// want") {
				want[fmt.Sprint(i+1)] = true
			}
		}
		if (name == "raw") != (len(want) > 0) {
			t.Fatalf("%s: %d want lines", name, len(want))
		}
		got := map[string]bool{}
		at := regexp.MustCompile(`view\.go:(\d+):`)
		for _, f := range findings {
			t.Logf("%s: %s", name, f)
			m := at.FindStringSubmatch(f)
			if m == nil || !want[m[1]] {
				t.Errorf("%s: unexpected finding %s", name, f)
				continue
			}
			got[m[1]] = true
		}
		for line := range want {
			if !got[line] {
				t.Errorf("%s: view.go:%s not reported", name, line)
			}
		}
	}
}
