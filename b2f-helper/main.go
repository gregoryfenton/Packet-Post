// Packet Post's B2F adapter. The wl2k-go library implements the FBB protocol.
package main

import (
	"bufio"
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"github.com/la5nta/wl2k-go/fbb"
)

type File struct {
	Name string `json:"name"`
	Data []byte `json:"data"`
}
type Mail struct {
	MID       string `json:"mid"`
	Sender    string `json:"sender"`
	Recipient string `json:"recipient"`
	Subject   string `json:"subject"`
	Body      string `json:"body"`
	Kind      string `json:"kind"`
	Files     []File `json:"files"`
	Date      string `json:"date"`
}
type Request struct {
	Raw      bool     `json:"raw"`
	FD       int      `json:"fd"`
	Call     string   `json:"call"`
	Target   string   `json:"target"`
	Locator  string   `json:"locator"`
	Banner   string   `json:"banner"`
	Debug    bool     `json:"debug"`
	Journal  string   `json:"journal"`
	Outbound []Mail   `json:"outbound"`
	Seen     []string `json:"seen"`
}
type Journal struct {
	Status  map[string]string `json:"status"`
	Inbound []Mail            `json:"inbound"`
	Error   string            `json:"error"`
	Trace   []string          `json:"trace,omitempty"`
}

// Keep only protocol control lines, never message payloads or login data.
type controlTrace struct{ lines []string }

func (t *controlTrace) Write(p []byte) (int, error) {
	for _, line := range strings.Split(string(p), "\n") {
		line = strings.TrimSpace(line)
		check := strings.TrimPrefix(line, ">")
		if len(check) >= 2 && check[0] == 'F' && strings.ContainsRune("ABCDQS>F", rune(check[1])) {
			if len(line) > 160 {
				line = line[:160]
			}
			t.lines = append(t.lines, line)
			if len(t.lines) > 40 {
				t.lines = t.lines[1:]
			}
		}
	}
	return len(p), nil
}

type Box struct {
	mu      sync.Mutex
	path    string
	journal Journal
	out     []*fbb.Message
	seen    map[string]bool
}

func (b *Box) save() error {
	data, err := json.Marshal(b.journal)
	if err != nil {
		return err
	}
	dir := filepath.Dir(b.path)
	tmpFile, err := os.CreateTemp(dir, ".journal-*.tmp")
	if err != nil {
		return err
	}
	tmp := tmpFile.Name()
	if _, err = tmpFile.Write(data); err != nil {
		_ = tmpFile.Close()
		_ = os.Remove(tmp)
		return err
	}
	if err = tmpFile.Chmod(0600); err != nil {
		_ = tmpFile.Close()
		_ = os.Remove(tmp)
		return err
	}
	if err = tmpFile.Close(); err != nil {
		_ = os.Remove(tmp)
		return err
	}
	if err = os.Rename(tmp, b.path); err != nil {
		_ = os.Remove(tmp)
		return err
	}
	return nil
}
func (b *Box) Prepare() error { return nil }
func (b *Box) GetOutbound(_ ...fbb.Address) []*fbb.Message {
	b.mu.Lock()
	defer b.mu.Unlock()
	var out []*fbb.Message
	for _, m := range b.out {
		if b.journal.Status[m.MID()] == "not_sent" || b.journal.Status[m.MID()] == "unknown" {
			b.journal.Status[m.MID()] = "unknown"
			out = append(out, m)
		}
	}
	if err := b.save(); err != nil {
		log.Print(err)
	}
	return out
}
func (b *Box) SetSent(mid string, rejected bool) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if rejected {
		b.journal.Status[mid] = "rejected"
	} else {
		b.journal.Status[mid] = "sent"
	}
	if err := b.save(); err != nil {
		log.Print(err)
	}
}
func (b *Box) SetDeferred(mid string) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.journal.Status[mid] = "deferred"
	if err := b.save(); err != nil {
		log.Print(err)
	}
}
func (b *Box) GetInboundAnswer(p fbb.Proposal) fbb.ProposalAnswer {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.seen[p.MID()] {
		return fbb.Reject
	}
	if p.Size() > 64*1024*1024 {
		return fbb.Defer
	}
	return fbb.Accept
}
func (b *Box) ProcessInbound(messages ...*fbb.Message) error {
	b.mu.Lock()
	defer b.mu.Unlock()
	for _, m := range messages {
		body, err := m.Body()
		if err != nil {
			return err
		}
		item := Mail{MID: m.MID(), Sender: m.From().String(), Subject: m.Subject(), Body: body, Kind: "P", Date: m.Date().UTC().Format(time.RFC3339)}
		if m.Type() == "Bulletin" {
			item.Kind = "B"
		}
		if m.Type() == "Traffic" {
			item.Kind = "T"
		}
		for _, a := range m.To() {
			item.Recipient = a.String()
			break
		}
		for _, f := range m.Files() {
			item.Files = append(item.Files, File{f.Name(), f.Data()})
		}
		b.journal.Inbound = append(b.journal.Inbound, item)
		if err := b.save(); err != nil {
			return err
		}
		b.seen[m.MID()] = true
	}
	return nil
}

// Preserve binary payload bytes while handling Telnet IAC negotiation.
type telnetConn struct {
	net.Conn
	r         *bufio.Reader
	lineDelay time.Duration
	raw       bool
}

func (c *telnetConn) Read(p []byte) (int, error) {
	if c.raw {
		return c.r.Read(p)
	}
	n := 0
	for n < len(p) {
		if n > 0 && c.r.Buffered() == 0 {
			break
		}
		v, err := c.r.ReadByte()
		if err != nil {
			if n > 0 {
				return n, nil
			}
			return 0, err
		}
		if v != 255 {
			p[n] = v
			n++
			continue
		}
		cmd, err := c.r.ReadByte()
		if err != nil {
			return n, err
		}
		if cmd == 255 {
			p[n] = 255
			n++
			continue
		}
		if cmd == 251 || cmd == 252 || cmd == 253 || cmd == 254 {
			opt, err := c.r.ReadByte()
			if err != nil {
				return n, err
			}
			if cmd == 251 {
				_, err = c.Conn.Write([]byte{255, 254, opt})
			}
			if cmd == 253 {
				_, err = c.Conn.Write([]byte{255, 252, opt})
			}
			if err != nil {
				return n, err
			}
		} else if cmd == 250 {
			prev := byte(0)
			for {
				x, err := c.r.ReadByte()
				if err != nil {
					return n, err
				}
				if prev == 255 && x == 240 {
					break
				}
				prev = x
			}
		}
	}
	return n, nil
}
func (c *telnetConn) Write(p []byte) (int, error) {
	// BPQ's terminal connection can combine adjacent command lines into a
	// single packet. Pace control lines so the SID is processed before FC/F>.
	if bytes.HasPrefix(p, []byte(";FW:")) {
		for _, line := range bytes.SplitAfter(p, []byte{'\r'}) {
			if len(line) == 0 {
				continue
			}
			if err := c.writeWire(line); err != nil {
				return 0, err
			}
			if c.lineDelay > 0 {
				time.Sleep(c.lineDelay)
			}
		}
		return len(p), nil
	}
	if err := c.writeWire(p); err != nil {
		return 0, err
	}
	if c.lineDelay > 0 && len(p) > 1 && p[0] == 'F' && p[len(p)-1] == '\r' {
		control := true
		for _, b := range p[:len(p)-1] {
			if b < 32 || b > 126 {
				control = false
				break
			}
		}
		if control {
			time.Sleep(c.lineDelay)
		}
	}
	return len(p), nil
}

func (c *telnetConn) writeWire(p []byte) error {
	escaped := make([]byte, 0, len(p))
	for _, v := range p {
		escaped = append(escaped, v)
		if v == 255 && !c.raw {
			escaped = append(escaped, 255)
		}
	}
	for len(escaped) > 0 {
		n, err := c.Conn.Write(escaped)
		if err != nil {
			return err
		}
		escaped = escaped[n:]
	}
	return nil
}
func run() error {
	var req Request
	if err := json.NewDecoder(io.LimitReader(os.Stdin, 100*1024*1024)).Decode(&req); err != nil {
		return err
	}
	box := &Box{path: req.Journal, seen: map[string]bool{}, journal: Journal{Status: map[string]string{}, Inbound: []Mail{}}}
	for _, mid := range req.Seen {
		box.seen[mid] = true
	}
	for _, item := range req.Outbound {
		m := fbb.NewMessage(fbb.Private, req.Call)
		m.Header.Set("Mid", item.MID)
		if item.Kind == "B" {
			m.Header.Set("Type", "Bulletin")
		}
		if item.Kind == "T" {
			m.Header.Set("Type", "Traffic")
		}
		m.SetFrom(item.Sender)
		m.AddTo(item.Recipient)
		m.SetSubject(item.Subject)
		if err := m.SetBody(item.Body); err != nil {
			return err
		}
		for _, f := range item.Files {
			m.AddFile(fbb.NewFile(f.Name, f.Data))
		}
		if err := m.Validate(); err != nil {
			return fmt.Errorf("invalid outbound %s: %w", item.MID, err)
		}
		box.out = append(box.out, m)
		box.journal.Status[item.MID] = "not_sent"
	}
	if err := box.save(); err != nil {
		return err
	}
	file := os.NewFile(uintptr(req.FD), "bbs")
	conn, err := net.FileConn(file)
	file.Close()
	if err != nil {
		return err
	}
	defer conn.Close()
	conn.SetDeadline(time.Now().Add(10 * time.Minute))
	var reader io.Reader = conn
	if req.Banner != "" {
		// The terminal prompt need not end with CR on a live BPQ connection.
		reader = io.MultiReader(strings.NewReader(strings.ReplaceAll(req.Banner, "\n", "\r")+"\r"), conn)
	}
	tc := &telnetConn{Conn: conn, r: bufio.NewReader(reader), lineDelay: 250 * time.Millisecond, raw: req.Raw}
	s := fbb.NewSession(req.Call, req.Target, req.Locator, box)
	trace := &controlTrace{}
	if req.Debug {
		s.SetLogger(log.New(trace, "", 0))
	} else {
		s.SetLogger(log.New(io.Discard, "", 0))
	}
	_, err = s.Exchange(tc)
	box.journal.Trace = trace.lines
	if err != nil {
		box.journal.Error = err.Error()
	}
	if saveErr := box.save(); saveErr != nil {
		return saveErr
	}
	return err
}
func main() {
	if err := run(); err != nil {
		if !errors.Is(err, io.EOF) {
			fmt.Fprintln(os.Stderr, err)
		}
		os.Exit(1)
	}
}
