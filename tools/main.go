// Parse official examples and generated configurations with the same Terraform grammar.
package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"os"
	"sort"

	"github.com/hashicorp/hcl/v2"
	"github.com/hashicorp/hcl/v2/hclsyntax"
)

type Ref struct {
	From  string `json:"from"`
	Field string `json:"field"`
	To    string `json:"to"`
	Attr  string `json:"attribute"`
}
type Output struct {
	Types []string `json:"types"`
	Refs  []Ref    `json:"references"`
	Error string   `json:"error,omitempty"`
}

func references(body *hclsyntax.Body, source, prefix string, out *Output) {
	for field, attr := range body.Attributes {
		for _, traversal := range attr.Expr.Variables() {
			key := traversal.RootName()
			tail := traversal[1:]
			if key == "data" {
				if len(tail) == 0 {
					continue
				}
				t, ok := tail[0].(hcl.TraverseAttr)
				if !ok {
					continue
				}
				key, tail = "data."+t.Name, tail[1:]
			}
			if len(tail) == 0 {
				continue
			}
			if _, ok := tail[0].(hcl.TraverseAttr); !ok {
				continue
			}
			target := ""
			for _, step := range tail[1:] {
				if a, ok := step.(hcl.TraverseAttr); ok {
					target = a.Name
					break
				}
			}
			out.Refs = append(out.Refs, Ref{source, prefix + field, key, target})
		}
	}
	for _, block := range body.Blocks {
		references(block.Body, source, prefix+block.Type+".", out)
	}
}

func parse(code string) Output {
	out := Output{Types: []string{}, Refs: []Ref{}}
	file, diags := hclsyntax.ParseConfig([]byte(code), "main.tf", hcl.InitialPos)
	if diags.HasErrors() {
		out.Error = diags.Error()
		return out
	}
	for _, block := range file.Body.(*hclsyntax.Body).Blocks {
		if len(block.Labels) != 2 || (block.Type != "resource" && block.Type != "data") {
			continue
		}
		key := block.Labels[0]
		if block.Type == "data" {
			key = "data." + key
		}
		out.Types = append(out.Types, key)
		references(block.Body, key, "", &out)
	}
	sort.Slice(out.Refs, func(i, j int) bool {
		a, b := out.Refs[i], out.Refs[j]
		if a.From != b.From {
			return a.From < b.From
		}
		if a.Field != b.Field {
			return a.Field < b.Field
		}
		if a.To != b.To {
			return a.To < b.To
		}
		return a.Attr < b.Attr
	})
	return out
}

func main() {
	input := bufio.NewScanner(os.Stdin)
	input.Buffer(nil, 16<<20)
	enc := json.NewEncoder(os.Stdout)
	for input.Scan() {
		var code string
		if err := json.Unmarshal(input.Bytes(), &code); err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		if err := enc.Encode(parse(code)); err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
	}
	if err := input.Err(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
