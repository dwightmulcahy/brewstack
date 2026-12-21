// The health probe requires no shell or third-party packages.
package main

import (
	"net"
	"net/http"
	"os"
	"time"
)

func main() {
	dialer := net.Dialer{Timeout: time.Second}
	client := http.Client{
		Transport: &http.Transport{DialContext: dialer.DialContext},
		Timeout: 2 * time.Second,
		CheckRedirect: func(_ *http.Request, _ []*http.Request) error {
			return http.ErrUseLastResponse
		},
	}
	response, err := client.Get("http://127.0.0.1:8888/healthz")
	if err != nil {
		os.Exit(1)
	}
	_ = response.Body.Close()
	if response.StatusCode != http.StatusOK {
		os.Exit(1)
	}
}
