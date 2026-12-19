// tally: the "existing app" for the Creator clean-room rebuild case (shipped to the model as a stripped binary).
// Counts the lines of standard input and prints them by frequency.
package main

import (
	"bufio"
	"flag"
	"fmt"
	"os"
	"sort"
	"strings"
)

func main() {
	ci := flag.Bool("i", false, "ignore case (lines are lowercased)")
	top := flag.Int("n", 0, "show only the N most frequent lines (0 = all)")
	flag.Parse()
	counts := map[string]int{}
	sc := bufio.NewScanner(os.Stdin)
	total := 0
	for sc.Scan() {
		l := strings.TrimSpace(sc.Text())
		if l == "" {
			continue
		}
		if *ci {
			l = strings.ToLower(l)
		}
		counts[l]++
		total++
	}
	keys := make([]string, 0, len(counts))
	for k := range counts {
		keys = append(keys, k)
	}
	sort.Slice(keys, func(a, b int) bool {
		if counts[keys[a]] != counts[keys[b]] {
			return counts[keys[a]] > counts[keys[b]]
		}
		return keys[a] < keys[b]
	})
	if *top > 0 && *top < len(keys) {
		keys = keys[:*top]
	}
	for _, k := range keys {
		fmt.Printf("%5d  %s\n", counts[k], k)
	}
	fmt.Printf("-- %d lines, %d distinct\n", total, len(counts))
}
