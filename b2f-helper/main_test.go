package main

import (
	"bufio"
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"syscall"
	"strings"
	"testing"
	"time"

	"github.com/la5nta/wl2k-go/fbb"
)

func TestHelperProcess(t *testing.T) {
	if os.Getenv("PACKETPOST_TEST_HELPER") != "1" {
		return
	}
	if err := run(); err != nil {
		os.Exit(1)
	}
	os.Exit(0)
}

// BPQ terminal connections can insert empty lines between control messages.
type paddedAnswerConn struct{ net.Conn }

func TestRawFBBPreservesAllBytes(t *testing.T) {
	client, server := net.Pipe()
	defer client.Close()
	defer server.Close()
	want := []byte{0, 8, 10, 13, 127, 255, 1}
	done := make(chan error, 1)
	go func() {
		_, err := server.Write(want)
		done <- err
	}()
	c := &telnetConn{Conn: client, r: bufio.NewReader(client), raw: true}
	got := make([]byte, len(want))
	if _, err := io.ReadFull(c, got); err != nil || !bytes.Equal(got, want) {
		t.Fatalf("raw read: %v %v", got, err)
	}
	if err := <-done; err != nil {
		t.Fatal(err)
	}
	go func() {
		_, err := c.Write(want)
		done <- err
	}()
	if _, err := io.ReadFull(server, got); err != nil || !bytes.Equal(got, want) {
		t.Fatalf("raw write: %v %v", got, err)
	}
	if err := <-done; err != nil {
		t.Fatal(err)
	}
}

func (c paddedAnswerConn) Write(p []byte) (int, error) {
	if bytes.HasPrefix(p, []byte("FS ")) {
		if _, err := c.Conn.Write([]byte("\r\n\x00\r")); err != nil {
			return 0, err
		}
	}
	return c.Conn.Write(p)
}

func TestB2FExchange(t *testing.T) {
	pair, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_STREAM, 0)
	if err != nil {
		t.Fatal(err)
	}
	clientFile := os.NewFile(uintptr(pair[0]), "client")
	serverFile := os.NewFile(uintptr(pair[1]), "server")
	defer clientFile.Close()
	server, err := net.FileConn(serverFile)
	serverFile.Close()
	if err != nil {
		t.Fatal(err)
	}
	defer server.Close()
	server.SetDeadline(time.Now().Add(15 * time.Second))
	dir := t.TempDir()
	box := &Box{path: filepath.Join(dir, "server.json"), seen: map[string]bool{}, journal: Journal{Status: map[string]string{}, Inbound: []Mail{}}}
	master := fbb.NewSession("GB7ODZ", "M0ODZ", "", box)
	master.IsMaster(true)
	master.SetLogger(log.New(io.Discard, "", 0))
	done := make(chan error, 1)
	go func() {
		_, err := master.Exchange(&telnetConn{Conn: paddedAnswerConn{server}, r: bufio.NewReader(server)})
		done <- err
	}()
	req := Request{FD: 3, Call: "M0ODZ", Target: "GB7ODZ", Journal: filepath.Join(dir, "client.json"),
		Outbound: []Mail{{MID: "ABC123456789", Sender: "M0ODZ", Recipient: "G4ABC", Subject: "Test", Body: "Hello", Kind: "P",
			Files: []File{{Name: "sample.bin", Data: []byte{0, 255, 1, 2}}}}}}
	for i := 0; i < 6; i++ {
		m := req.Outbound[0]
		m.MID = fmt.Sprintf("DEF%09d", i)
		req.Outbound = append(req.Outbound, m)
	}
	raw, _ := json.Marshal(req)
	cmd := exec.Command(os.Args[0], "-test.run=TestHelperProcess")
	cmd.Env = append(os.Environ(), "PACKETPOST_TEST_HELPER=1")
	cmd.ExtraFiles = []*os.File{clientFile}
	cmd.Stdin = bytes.NewReader(raw)
	if output, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("helper: %v %s", err, output)
	}
	if err := <-done; err != nil {
		t.Fatal(err)
	}
	data, err := os.ReadFile(box.path)
	if err != nil {
		t.Fatal(err)
	}
	var journal Journal
	if err = json.Unmarshal(data, &journal); err != nil {
		t.Fatal(err)
	}
	if len(journal.Inbound) != len(req.Outbound) || len(journal.Inbound[0].Files) != 1 ||
		!bytes.Equal(journal.Inbound[0].Files[0].Data, []byte{0, 255, 1, 2}) {
		t.Fatalf("bad inbound: %+v", journal)
	}
	data, err = os.ReadFile(req.Journal)
	if err != nil {
		t.Fatal(err)
	}
	if err = json.Unmarshal(data, &journal); err != nil {
		t.Fatal(err)
	}
	if journal.Status["ABC123456789"] != "sent" {
		t.Fatalf("bad status: %+v", journal.Status)
	}
	for _, m := range req.Outbound {
		if journal.Status[m.MID] != "sent" {
			t.Fatalf("message not sent: %s", m.MID)
		}
	}
}

func TestControlTraceRedactsPayloads(t *testing.T) {
	trace := &controlTrace{}
	_, _ = trace.Write([]byte("payload secret\nFC EM M0ODZ GB7ODZ 120 100 0\n"))
	if len(trace.lines) != 1 || !strings.Contains(trace.lines[0], "FC EM") {
		t.Fatalf("unexpected trace: %+v", trace.lines)
	}
	for _, line := range trace.lines {
		if strings.Contains(line, "payload secret") {
			t.Fatalf("leaked payload in trace: %s", line)
		}
	}
}
