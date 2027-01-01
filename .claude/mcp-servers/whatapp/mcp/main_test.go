package main

import (
	"strings"
	"testing"
)

func TestSanitizeCallText(t *testing.T) {
	text := `<|style:singing|><|emotion:elation|>Twinkle twinkle little star "how I wonder" what you are.`
	got := sanitizeCallText(text)
	want := `<|style:singing|><|emotion:elation|>Twinkle twinkle little star how I wonder what you are.`
	if got != want {
		t.Fatalf("got %q want %q", got, want)
	}
}

func TestSanitizeCallTextCapsSpokenWordsAndDropsTrailingTags(t *testing.T) {
	var b strings.Builder
	for i := 0; i < 35; i++ {
		b.WriteString("word ")
	}
	b.WriteString("<|prosody:pause|> trailing")
	got := sanitizeCallText("<|emotion:elation|>" + b.String())
	if strings.Contains(got, "trailing") || strings.Contains(got, "pause") {
		t.Fatalf("trailing tags/words kept past limit: %q", got)
	}
	if n := len(strings.Fields(got)); n != 30 { // leading tag attached to first word + 29 more
		t.Fatalf("got %d whitespace tokens: %q", n, got)
	}
	if !strings.HasPrefix(got, "<|emotion:elation|>word") {
		t.Fatalf("leading tag lost: %q", got)
	}
}
