# Common Expressions

Expressions in [the common dialect](common.temper.md): a parser that
reads the common lexer's tokens into a syntax tree, the checks an
expression alone can show, and a printer that writes the tree back as
canonical common SQL. [Statements](common-statements.temper.md) use
these for their columns, conditions, and values, and expressions hold
statements in turn, as subqueries; [rendering](common-rendering.temper.md)
for each database writes from the same tree.

The grammar, with keywords in any case:

```ebnf
expr      = or
or        = and {"OR" and}
and       = not {"AND" not}
not       = "NOT" not | predicate
predicate = concat [cmp concat | "IS" ["NOT"] "NULL"
            | ["NOT"] "IN" (subquery | "(" expr {"," expr} ")")
            | ["NOT"] "BETWEEN" concat "AND" concat
            | ["NOT"] "LIKE" concat ["ESCAPE" STRING]]
concat    = sum {"||" sum}
sum       = product {("+" | "-") product}
product   = unary {("*" | "/" | "%") unary}
unary     = ("-" | "+") unary | primary
primary   = INTEGER | DECIMAL | STRING | "NULL" | "TRUE" | "FALSE"
          | VALUE_HOLE | column | "(" expr ")" | subquery
          | "EXISTS" subquery | case | cast | call
subquery  = "(" (select | QUERY) ")"
case      = "CASE" [expr] ("WHEN" expr "THEN" expr)+ ["ELSE" expr] "END"
cast      = "CAST" "(" expr "AS" ("INTEGER" | "DOUBLE" | "TEXT") ")"
call      = "COUNT" "(" "*" ")" | FUNCTION "(" ["DISTINCT"] [expr {"," expr}] ")"
column    = name ["." name]
name      = BARE | QUOTED | NAME_HOLE
cmp       = "=" | "<>" | "!=" | "<" | "<=" | ">" | ">="
```

Where the databases read the same text differently, the parser
refuses it rather than pick one reading:

- **No chains:** a comparison, `IS`, `IN`, `BETWEEN`, or `LIKE` can't
  be the operand of another without parentheses (`a = b = c`, or
  `a = b IS NULL`), since the databases group them differently or
  refuse them.
- **`||` beside arithmetic** needs parentheses: SQLite reads
  `'a' || 1 + 2` as `('a' || 1) + 2`, PostgreSQL and DuckDB as
  `'a' || (1 + 2)`.
- **Names** have at most two parts (`t.c`), since DuckDB can read a
  third as a field, and a word used as a name must be lowercase, as a
  bare name must.
- **Functions:** `ABS`, `AVG`, `COALESCE` (2 or more arguments),
  `COUNT`, `LENGTH`, `LOWER`, `MAX`, `MIN`, `NULLIF`, `REPLACE`,
  `SUBSTR` (2 or 3), `SUM`, `TRIM` (1, since the others take a set of
  characters to remove as a second argument, and MySQL takes none: its
  `TRIM(r FROM s)` removes a whole string), and `UPPER`. `DISTINCT` goes only in an aggregate (`AVG`, `COUNT`,
  `MAX`, `MIN`, and `SUM`), and `*` only in `COUNT(*)`.
- **Holes by kind:** a value goes wherever an expression does; a name
  only in a column (`${t}.${c}`); and a nested query, which must be a
  `SELECT`, only as `(${q})`, in `IN (${q})`, or after `EXISTS`, as a
  `SELECT` written in place may.
- **Depth:** nesting stops at 64 levels, counting parentheses,
  prefixes, and operators, so recursion is safe on every backend.

Problems give the line and column, as the lexer's do.

## The tree

Every node keeps a token, for problems: its operator or keyword, or
its first token. `depth` counts the levels under it, itself included.
Holes keep their place among the template's holes, so the tree doesn't
hold the values themselves.

    sealed interface CommonExpr {
      public get at(): CommonToken;
      public get depth(): Int;
    }

A literal: an integer, a decimal, a string, `NULL`, `TRUE`, or `FALSE`.

    class LiteralExpr(public at: CommonToken, public depth: Int, public literal: Int) extends CommonExpr {}

    let literalInteger = 1;
    let literalDecimal = 2;
    let literalString = 3;
    let literalNull = 4;
    let literalTrue = 5;
    let literalFalse = 6;

A value hole, and a column, `c` or `t.c`, each part a name or a name
hole.

    class ValueExpr(public at: CommonToken, public depth: Int, public hole: Int) extends CommonExpr {}

    class CommonName(public token: CommonToken, public hole: Int) {}

    class ColumnExpr(
      public at: CommonToken,
      public depth: Int,
      public table: CommonName?,
      public column: CommonName,
    ) extends CommonExpr {}

A subquery, `(SELECT …)` or `(${q})`, which `EXISTS` and `IN` take
too. A nested query's tokens are in the template's, so its tree is
here as if written in place.

    class SubqueryExpr(public at: CommonToken, public depth: Int, public query: SelectStatement) extends CommonExpr {}

    class ExistsExpr(public at: CommonToken, public depth: Int, public query: SubqueryExpr) extends CommonExpr {}

Operators: `NOT` and the signs take one operand; arithmetic and
comparisons two; and `AND`, `OR`, and `||` a chain.

    class UnaryExpr(public at: CommonToken, public depth: Int, public op: Int, public operand: CommonExpr) extends CommonExpr {}

    class BinaryExpr(
      public at: CommonToken,
      public depth: Int,
      public op: Int,
      public left: CommonExpr,
      public right: CommonExpr,
    ) extends CommonExpr {}

    class ChainExpr(public at: CommonToken, public depth: Int, public op: Int, public operands: List<CommonExpr>) extends CommonExpr {}

    let opOr = 1;
    let opAnd = 2;
    let opNot = 3;
    let opEq = 4;
    let opNe = 5;
    let opLt = 6;
    let opLe = 7;
    let opGt = 8;
    let opGe = 9;
    let opConcat = 10;
    let opAdd = 11;
    let opSub = 12;
    let opMul = 13;
    let opDiv = 14;
    let opMod = 15;
    let opNeg = 16;
    let opPos = 17;

    let opTexts: List<String> = [
      "", "OR", "AND", "NOT", "=", "<>", "<", "<=", ">", ">=", "||", "+", "-", "*", "/", "%", "-", "+",
    ];

The predicates.

    class IsNullExpr(public at: CommonToken, public depth: Int, public operand: CommonExpr, public negated: Boolean) extends CommonExpr {}

    class InListExpr(
      public at: CommonToken,
      public depth: Int,
      public operand: CommonExpr,
      public negated: Boolean,
      public items: List<CommonExpr>,
    ) extends CommonExpr {}

    class InQueryExpr(
      public at: CommonToken,
      public depth: Int,
      public operand: CommonExpr,
      public negated: Boolean,
      public query: SubqueryExpr,
    ) extends CommonExpr {}

    class BetweenExpr(
      public at: CommonToken,
      public depth: Int,
      public operand: CommonExpr,
      public negated: Boolean,
      public low: CommonExpr,
      public high: CommonExpr,
    ) extends CommonExpr {}

    class LikeExpr(
      public at: CommonToken,
      public depth: Int,
      public operand: CommonExpr,
      public negated: Boolean,
      public pattern: CommonExpr,
      // The ESCAPE string, if any.
      public escape: CommonToken?,
    ) extends CommonExpr {}

`CASE`, with a subject in its simple form, and `CAST`.

    class CaseExpr(
      public at: CommonToken,
      public depth: Int,
      public subject: CommonExpr?,
      public whens: List<CommonExpr>,
      public thens: List<CommonExpr>,
      public otherwise: CommonExpr?,
    ) extends CommonExpr {}

    class CastExpr(public at: CommonToken, public depth: Int, public operand: CommonExpr, public target: Int) extends CommonExpr {}

    let castInteger = 1;
    let castDouble = 2;
    let castText = 3;

    let castNames: List<String> = ["", "INTEGER", "DOUBLE", "TEXT"];

A function call. `COUNT(*)` is `COUNT` with no arguments.

    class CallExpr(
      public at: CommonToken,
      public depth: Int,
      public callee: Int,
      public distinct: Boolean,
      public args: List<CommonExpr>,
    ) extends CommonExpr {
      public static isAggregate(callee: Int): Boolean {
        callee == fnAvg || callee == fnCount || callee == fnMax || callee == fnMin || callee == fnSum
      }
    }

    let fnAbs = 1;
    let fnAvg = 2;
    let fnCoalesce = 3;
    let fnCount = 4;
    let fnLength = 5;
    let fnLower = 6;
    let fnMax = 7;
    let fnMin = 8;
    let fnNullif = 9;
    let fnReplace = 10;
    let fnSubstr = 11;
    let fnSum = 12;
    let fnTrim = 13;
    let fnUpper = 14;

    let functionNames: List<String> = [
      "", "ABS", "AVG", "COALESCE", "COUNT", "LENGTH", "LOWER", "MAX", "MIN", "NULLIF", "REPLACE",
      "SUBSTR", "SUM", "TRIM", "UPPER",
    ];

    let commonFunctions: Map<String, Int> = new Map([
      new Pair("abs", fnAbs), new Pair("avg", fnAvg), new Pair("coalesce", fnCoalesce),
      new Pair("count", fnCount), new Pair("length", fnLength), new Pair("lower", fnLower),
      new Pair("max", fnMax), new Pair("min", fnMin), new Pair("nullif", fnNullif),
      new Pair("replace", fnReplace), new Pair("substr", fnSubstr), new Pair("sum", fnSum),
      new Pair("trim", fnTrim), new Pair("upper", fnUpper),
    ]);

How deep an expression may nest.

    let maxDepth = 64;
    let deepMessage = "expression nested more than 64 deep";

## The parser

A recursive-descent parser over a lexer's tokens, once the lexer has
read the whole template without a problem. It gives null (or false,
for steps that only check) at the first problem, which `problem` then
gives, placed as the lexer places its own. Its token helpers are public for the
[statement parser](common-statements.temper.md), which works on the
same tokens.

    class CommonParser(public lexer: CommonLexer) {
      private var pos: Int = 0;
      // Value and name holes taken so far.
      public var holes: Int = 0;
      public var nesting: Int = 0;
      // The arithmetic operator outside parentheses in the operand just
      // read, if any, since `||` beside one needs parentheses.
      private var bareAt: CommonToken? = null;
      public var problem: String? = null;

`parseExpression` reads the whole template as one expression.

      public parseExpression(): CommonExpr? {
        let e = expression() ?? return null;
        let t = peek();
        if (t != null) {
          if (isSymbol(t, char')')) { report("unmatched )", t); }
          report("expected the end of the expression", t);
          return null
        }
        e
      }

`parseStatement` reads the whole template as one statement.

      public parseStatement(): CommonStatement? {
        new StatementParser(this).whole()
      }

      public expression(): CommonExpr? {
        enter() || return null;
        let e = disjunction() ?? return null;
        nesting -= 1;
        e
      }

      private disjunction(): CommonExpr? {
        let first = conjunction() ?? return null;
        if (!isKeyword(peek(), "or")) { return first; }
        let at = advance();
        let operands = new ListBuilder<CommonExpr>();
        operands.add(first);
        var depth = first.depth;
        while (true) {
          let next = conjunction() ?? return null;
          operands.add(next);
          depth = larger(depth, next.depth);
          if (!isKeyword(peek(), "or")) { break; }
          advance();
        }
        deep(new ChainExpr(at, depth + 1, opOr, operands.toList()))
      }

      private conjunction(): CommonExpr? {
        let first = negation() ?? return null;
        if (!isKeyword(peek(), "and")) { return first; }
        let at = advance();
        let operands = new ListBuilder<CommonExpr>();
        operands.add(first);
        var depth = first.depth;
        while (true) {
          let next = negation() ?? return null;
          operands.add(next);
          depth = larger(depth, next.depth);
          if (!isKeyword(peek(), "and")) { break; }
          advance();
        }
        deep(new ChainExpr(at, depth + 1, opAnd, operands.toList()))
      }

      private negation(): CommonExpr? {
        if (!isKeyword(peek(), "not")) { return predicate(); }
        let at = advance();
        enter() || return null;
        let operand = negation() ?? return null;
        nesting -= 1;
        deep(new UnaryExpr(at, operand.depth + 1, opNot, operand))
      }

A predicate: at most one comparison, `IS`, `IN`, `BETWEEN`, or `LIKE`.

      private predicate(): CommonExpr? {
        let left = concatenation() ?? return null;
        if (peek() == null) { return left; }
        let t = lexer.tokens[pos];
        let op = comparison(t);
        var e = left;
        if (op >= opEq && op <= opGe) {
          advance();
          let right = concatenation() ?? return null;
          e = new BinaryExpr(t, larger(left.depth, right.depth) + 1, op, left, right);
        } else if (isKeyword(t, "is")) {
          advance();
          let negated = isKeyword(peek(), "not");
          if (negated) { advance(); }
          if (!isKeyword(peek(), "null")) { report("expected NULL", peek()); return null }
          advance();
          e = new IsNullExpr(t, left.depth + 1, left, negated);
        } else {
          let negated = isKeyword(t, "not");
          if (negated) {
            if (!negatable(peekAt(1))) { report("expected IN, BETWEEN, or LIKE after NOT", peekAt(1)); return null }
            advance();
          }
          let word = peek();
          if (isKeyword(word, "in")) {
            advance();
            e = inPredicate(t, left, negated) ?? return null;
          } else if (isKeyword(word, "between")) {
            advance();
            let low = concatenation() ?? return null;
            if (!isKeyword(peek(), "and")) { report("expected AND", peek()); return null }
            advance();
            let high = concatenation() ?? return null;
            let depth = larger(left.depth, larger(low.depth, high.depth)) + 1;
            e = new BetweenExpr(t, depth, left, negated, low, high);
          } else if (isKeyword(word, "like")) {
            advance();
            let pattern = concatenation() ?? return null;
            var escape: CommonToken? = null;
            if (isKeyword(peek(), "escape")) {
              advance();
              let s = peek();
              if (s == null || s.kind != tokenString) { report("expected a string after ESCAPE", s); return null }
              escape = advance();
            }
            e = new LikeExpr(t, larger(left.depth, pattern.depth) + 1, left, negated, pattern, escape);
          } else if (isKeyword(word, "ilike")) {
            report("ILIKE isn't common SQL", word);
            return null
          } else {
            return left;
          }
        }
        let after = peek();
        if (startsPredicate(after)) { report("comparisons don't chain; add parentheses", after); return null }
        deep(e)
      }

`IN`, after the keyword: a nested query, or a list.

      private inPredicate(at: CommonToken, left: CommonExpr, negated: Boolean): CommonExpr? {
        expectSymbol(char'(') || return null;
        if (startsQuery(peek())) {
          let query = subquery() ?? return null;
          return new InQueryExpr(at, larger(left.depth, query.depth) + 1, left, negated, query);
        }
        let items = new ListBuilder<CommonExpr>();
        var depth = left.depth;
        while (true) {
          let item = expression() ?? return null;
          items.add(item);
          depth = larger(depth, item.depth);
          if (!isSymbol(peek(), char',')) { break; }
          advance();
        }
        expectSymbol(char')') || return null;
        new InListExpr(at, depth + 1, left, negated, items.toList())
      }

`||` chains, refusing an arithmetic operand outside parentheses.

      private concatenation(): CommonExpr? {
        let first = sum() ?? return null;
        if (comparison(peek()) != opConcat) { return first; }
        let at = advance();
        tightBeside() || return null;
        let operands = new ListBuilder<CommonExpr>();
        operands.add(first);
        var depth = first.depth;
        while (true) {
          let next = sum() ?? return null;
          tightBeside() || return null;
          operands.add(next);
          depth = larger(depth, next.depth);
          if (comparison(peek()) != opConcat) { break; }
          advance();
        }
        deep(new ChainExpr(at, depth + 1, opConcat, operands.toList()))
      }

      private tightBeside(): Boolean {
        let bare = bareAt;
        if (bare != null) {
          report("arithmetic beside || needs parentheses; databases group them differently", bare);
          return false
        }
        true
      }

      private sum(): CommonExpr? {
        var e = product() ?? return null;
        var bare = bareAt;
        while (true) {
          let op = comparison(peek());
          if (op != opAdd && op != opSub) { break; }
          let t = advance();
          let right = product() ?? return null;
          e = deep(new BinaryExpr(t, larger(e.depth, right.depth) + 1, op, e, right)) ?? return null;
          bare = t;
        }
        bareAt = bare;
        e
      }

      private product(): CommonExpr? {
        var e = unary() ?? return null;
        var bare: CommonToken? = null;
        while (true) {
          let op = comparison(peek());
          if (op != opMul && op != opDiv && op != opMod) { break; }
          let t = advance();
          let right = unary() ?? return null;
          e = deep(new BinaryExpr(t, larger(e.depth, right.depth) + 1, op, e, right)) ?? return null;
          bare = t;
        }
        bareAt = bare;
        e
      }

      private unary(): CommonExpr? {
        let op = comparison(peek());
        if (op != opSub && op != opAdd) { return primary(); }
        let t = advance();
        enter() || return null;
        let operand = unary() ?? return null;
        nesting -= 1;
        deep(new UnaryExpr(t, operand.depth + 1, if (op == opSub) { opNeg } else { opPos }, operand))
      }

      private primary(): CommonExpr? {
        let t = need("expected an expression") ?? return null;
        let kind = t.kind;
        if (kind == tokenInteger || kind == tokenDecimal || kind == tokenString) {
          advance();
          let literal = if (kind == tokenInteger) {
            literalInteger
          } else if (kind == tokenDecimal) {
            literalDecimal
          } else {
            literalString
          };
          return new LiteralExpr(t, 1, literal);
        }
        if (kind == tokenValueHole) {
          if (isSymbol(peekAt(1), char'.')) { report("value where a name goes", t); return null }
          advance();
          return new ValueExpr(t, 1, holes - 1);
        }
        if (kind == tokenName || kind == tokenQuotedName || kind == tokenWord || kind == tokenNameHole) {
          if (isSymbol(peekAt(1), char'(')) { return call(); }
          return column();
        }
        if (kind == tokenQueryStart) {
          report("nested query needs its own parentheses", t);
          return null
        }
        if (isSymbol(t, char'(')) {
          advance();
          if (startsQuery(peek())) { return subquery(); }
          let e = expression() ?? return null;
          expectSymbol(char')') || return null;
          return e;
        }
        let word = t.word;
        if (kind == tokenKeyword) {
          if (word == "null" || word == "true" || word == "false") {
            advance();
            let literal = if (word == "null") {
              literalNull
            } else if (word == "true") {
              literalTrue
            } else {
              literalFalse
            };
            return new LiteralExpr(t, 1, literal);
          }
          if (word == "case") { return caseExpr(); }
          if (word == "cast") { return castExpr(); }
          if (word == "exists") {
            advance();
            expectSymbol(char'(') || return null;
            let inner = peek();
            if (!startsQuery(inner)) { report("expected SELECT or a nested query", inner); return null }
            let query = subquery() ?? return null;
            return deep(new ExistsExpr(t, query.depth + 1, query));
          }
          if (word == "not") {
            report("NOT here needs parentheses", t);
            return null
          }
          if (word == "select") {
            report("a subquery needs its own parentheses", t);
            return null
          }
        }
        report("expected an expression", t);
        return null
      }

A subquery, just after its `(`: a `SELECT`, or a nested query, which
must be one, alone in the parentheses.

      public subquery(): SubqueryExpr? {
        let t = need("expected SELECT or a nested query") ?? return null;
        enter() || return null;
        let statements = new StatementParser(this);
        let query = if (t.kind == tokenQueryStart) { (statements.nestedSelect() ?? return null) } else { (statements.select() ?? return null) };
        nesting -= 1;
        let close = peek();
        if (!isSymbol(close, char')')) {
          if (t.kind == tokenQueryStart) {
            report("nested query needs its own parentheses", t);
          } else {
            report("expected )", close);
          }
          return null
        }
        advance();
        let e = new SubqueryExpr(t, query.depth + 1, query);
        if (e.depth > maxDepth) { report(deepMessage, t); return null }
        e
      }

      public startsQuery(t: CommonToken?): Boolean {
        t != null && (t.kind == tokenQueryStart || isKeyword(t, "select"))
      }

      private column(): CommonExpr? {
        let first = name() ?? return null;
        if (!isSymbol(peek(), char'.')) { return new ColumnExpr(first.token, 1, null, first); }
        advance();
        let second = name() ?? return null;
        let dot = peek();
        if (isSymbol(dot, char'.')) { report("name with more than two parts", dot); return null }
        new ColumnExpr(first.token, 1, first, second)
      }

      public name(): CommonName? {
        let t = need("expected a name") ?? return null;
        let kind = t.kind;
        if (kind != tokenName && kind != tokenQuotedName && kind != tokenWord && kind != tokenNameHole) {
          let message = if (kind == tokenValueHole) {
            "value where a name goes"
          } else if (kind == tokenQueryStart) {
            "nested query where a name goes"
          } else {
            "expected a name"
          };
          report(message, t);
          return null
        }
        if (kind == tokenWord && lexer.tokenText(t) != t.word) {
          report("bare name not lowercase; quote it to keep its case", t);
          return null
        }
        advance();
        new CommonName(t, if (kind == tokenNameHole) { holes - 1 } else { -1 })
      }

      private call(): CommonExpr? {
        let t = advance();
        let callee = if (t.kind == tokenWord) { commonFunctions.getOr(t.word, 0) } else { 0 };
        if (callee == 0) {
          report("unknown function ${lexer.tokenText(t)}", t);
          return null
        }
        advance();
        let args = new ListBuilder<CommonExpr>();
        if (callee == fnCount && isSymbol(peek(), char'*')) {
          advance();
          expectSymbol(char')') || return null;
          return new CallExpr(t, 1, callee, false, args.toList());
        }
        let d = peek();
        let distinct = isKeyword(d, "distinct");
        if (distinct) {
          if (!CallExpr.isAggregate(callee)) { report("DISTINCT outside an aggregate", d); return null }
          advance();
        }
        var depth = 0;
        if (!isSymbol(peek(), char')')) {
          while (true) {
            let arg = expression() ?? return null;
            args.add(arg);
            depth = larger(depth, arg.depth);
            if (!isSymbol(peek(), char',')) { break; }
            advance();
          }
        }
        expectSymbol(char')') || return null;
        let most = mostArgs(callee);
        if (args.length < fewestArgs(callee) || (most >= 0 && args.length > most)) {
          report("${functionNames[callee]} takes ${arityText(callee)}", t);
          return null
        }
        deep(new CallExpr(t, depth + 1, callee, distinct, args.toList()))
      }

      private caseExpr(): CommonExpr? {
        let t = advance();
        var depth = 0;
        var subject: CommonExpr? = null;
        if (!isKeyword(peek(), "when")) {
          let s = expression() ?? return null;
          subject = s;
          depth = s.depth;
        }
        if (!isKeyword(peek(), "when")) { report("expected WHEN", peek()); return null }
        let whens = new ListBuilder<CommonExpr>();
        let thens = new ListBuilder<CommonExpr>();
        while (isKeyword(peek(), "when")) {
          advance();
          let w = expression() ?? return null;
          if (!isKeyword(peek(), "then")) { report("expected THEN", peek()); return null }
          advance();
          let r = expression() ?? return null;
          whens.add(w);
          thens.add(r);
          depth = larger(depth, larger(w.depth, r.depth));
        }
        var otherwise: CommonExpr? = null;
        if (isKeyword(peek(), "else")) {
          advance();
          let o = expression() ?? return null;
          otherwise = o;
          depth = larger(depth, o.depth);
        }
        if (!isKeyword(peek(), "end")) { report("expected END", peek()); return null }
        advance();
        deep(new CaseExpr(t, depth + 1, subject, whens.toList(), thens.toList(), otherwise))
      }

      private castExpr(): CommonExpr? {
        let t = advance();
        expectSymbol(char'(') || return null;
        let operand = expression() ?? return null;
        if (!isKeyword(peek(), "as")) { report("expected AS", peek()); return null }
        advance();
        let named = peek();
        var target = 0;
        if (named != null) {
          let w = if (named.kind == tokenWord) { named.word } else { "" };
          target = if (w == "integer") {
            castInteger
          } else if (w == "double") {
            castDouble
          } else if (w == "text") {
            castText
          } else {
            0
          };
        }
        if (target == 0) { report("expected INTEGER, DOUBLE, or TEXT", named); return null }
        advance();
        expectSymbol(char')') || return null;
        deep(new CastExpr(t, operand.depth + 1, operand, target))
      }

### Tokens

      public peek(): CommonToken? { peekAt(0) }

`need` gives the next token, or null with a message at the end.

      public need(message: String): CommonToken? {
        let t = peek();
        if (t != null) { return t; }
        report(message, null);
        return null
      }

      public peekAt(ahead: Int): CommonToken? {
        let tokens = lexer.tokens;
        if (pos + ahead < tokens.length) { tokens[pos + ahead] } else { null }
      }

`advance` steps past the next token and gives it, which callers that
have already peeked at it don't need.

      @ignoredResult
      public advance(): CommonToken {
        let t = lexer.tokens[pos];
        pos += 1;
        if (t.kind == tokenValueHole || t.kind == tokenNameHole) { holes += 1; }
        t
      }

      public isKeyword(t: CommonToken?, word: String): Boolean {
        t != null && t.kind == tokenKeyword && t.word == word
      }

      public isSymbol(t: CommonToken?, c: Int): Boolean {
        t != null && t.kind == tokenSymbol && lexer.runs[t.run][t.begin] == c
      }

`comparison` gives the operator a symbol is, comparisons and
arithmetic both, or 0.

      private comparison(t: CommonToken?): Int {
        if (t != null) {
          if (t.kind == tokenSymbol) { return operatorOf(t); }
        }
        0
      }

      private operatorOf(t: CommonToken): Int {
        let text = lexer.runs[t.run];
        let c = text[t.begin];
        let next = text.next(t.begin);
        if (next < t.end) {
          let d = text[next];
          return if (c == char'<' && d == char'=') {
            opLe
          } else if (c == char'<' || c == char'!') {
            opNe
          } else if (c == char'>') {
            opGe
          } else {
            opConcat
          };
        }
        if (c == char'=') {
          opEq
        } else if (c == char'<') {
          opLt
        } else if (c == char'>') {
          opGt
        } else if (c == char'+') {
          opAdd
        } else if (c == char'-') {
          opSub
        } else if (c == char'*') {
          opMul
        } else if (c == char'/') {
          opDiv
        } else if (c == char'%') {
          opMod
        } else {
          0
        }
      }

Whether a token starts a predicate, which can't follow another.

      private startsPredicate(t: CommonToken?): Boolean {
        let op = comparison(t);
        (op >= opEq && op <= opGe) || isKeyword(t, "is") || negatable(t) ||
          (isKeyword(t, "not") && negatable(peekAt(1)))
      }

      private negatable(t: CommonToken?): Boolean {
        isKeyword(t, "in") || isKeyword(t, "between") || isKeyword(t, "like")
      }

      public expectSymbol(c: Int): Boolean {
        let t = peek();
        if (!isSymbol(t, c)) {
          report("expected ${shown(c)}", t);
          return false
        }
        advance();
        true
      }

### Depth and problems

      public enter(): Boolean {
        nesting += 1;
        if (nesting > maxDepth) {
          report(deepMessage, peek());
          return false
        }
        true
      }

      private deep(e: CommonExpr): CommonExpr? {
        if (e.depth > maxDepth) {
          report(deepMessage, e.at);
          return null
        }
        e
      }

`report` places a problem at a token, or at the end for none.

      public report(message: String, t: CommonToken?): Void {
        if (problem != null) { return; }
        problem = if (t != null) {
          lexer.located(message, t.line, t.column, t.offset)
        } else {
          lexer.locate(message)
        };
      }

      private larger(a: Int, b: Int): Int { if (a > b) { a } else { b } }

How many arguments each function takes, and how a problem says so.

      private fewestArgs(callee: Int): Int {
        if (callee == fnCoalesce || callee == fnNullif || callee == fnSubstr) {
          2
        } else if (callee == fnReplace) {
          3
        } else {
          1
        }
      }

      private mostArgs(callee: Int): Int {
        if (callee == fnCoalesce) {
          -1
        } else if (callee == fnNullif) {
          2
        } else if (callee == fnReplace || callee == fnSubstr) {
          3
        } else {
          1
        }
      }

      private arityText(callee: Int): String {
        if (callee == fnCoalesce) {
          "2 or more arguments"
        } else if (callee == fnNullif) {
          "2 arguments"
        } else if (callee == fnSubstr) {
          "2 or 3 arguments"
        } else if (callee == fnReplace) {
          "3 arguments"
        } else {
          "1 argument"
        }
      }
    }

## Checks

What an expression shows about whether it means the same on every
database, given the values in its holes. Subqueries are checked as
[statements](common-statements.temper.md) are. Kinds are what the text
and values show: a literal's, a value's, or an operator's result, and
unknown for columns and nested queries. The checker refuses:

- **Kinds that databases convert differently:** text or a boolean in
  arithmetic, a number or text where a condition goes, comparing a
  number, text, or boolean with another of those, `CASE` results or
  `COALESCE` arguments of different kinds, a number in `LIKE` or a text
  function, text in `ABS`, `AVG`, or `SUM`, and a boolean in `||` or
  in any function but `COALESCE`, `COUNT`, and `NULLIF`.
  PostgreSQL and DuckDB refuse most of these, while SQLite and MySQL
  convert.
- **Division:** `/` without a float operand (a float value, a decimal,
  `AVG`, or a `CAST` to `DOUBLE`, or arithmetic on one), since SQLite
  and PostgreSQL divide integers to an integer; `%` with a float,
  which SQLite truncates; and `/` or `%` by a constant zero (a
  literal, a value, or arithmetic on them), which gives `NULL`, an
  error, infinity, or NaN.
- **Constant arithmetic** past a 64-bit integer or a finite float,
  such as `-${v}` with the smallest integer, `${v} + 1` with the
  largest, or `${v} * 10.0` with a float near the largest: SQLite
  turns to a float or infinity, DuckDB, MySQL, and MariaDB widen a
  negation, and the others fail; see [constants](#constants).
- **Values** that can't mean the same everywhere: a float that's
  infinite or NaN (SQLite reads NaN as `NULL`, and MySQL takes
  neither), or subnormal, with a MySQL profile a target (outside the
  range its manual gives `DOUBLE`); and text with NUL (PostgreSQL
  refuses it, and SQLite's functions stop there) or lone surrogates.
- **Floats written as text:** a float in `||` or cast to `TEXT`, which
  the databases write differently (`1.0` or `1`, say), and a float cast
  to `INTEGER`, which SQLite truncates and the others round.
- **Casts:** of a boolean, and of a string that isn't a plain number to
  `INTEGER` or `DOUBLE`.
- **`NULL`:** a comparison with `NULL`, `NULL` in an `IN` list, or
  `WHEN NULL` in a simple `CASE`, which are never true; use `IS NULL`.
  A value hole holding null counts the same as `NULL` written in the
  text, since every value is known when the query is built:
  `a = ${null}` is refused, while `COALESCE(${null}, a)` is fine.
- **`LIKE`:** without `ESCAPE`, only a literal pattern without `\`,
  since PostgreSQL, MySQL, and MariaDB read `\` in it as an escape,
  SQLite and DuckDB don't, and under `NO_BACKSLASH_ESCAPES` MariaDB
  still does (checked) but MySQL doesn't (by its manual); with it, one
  character other than `'`, `%`, or `_`, and in a pattern that's a
  literal or a value, only before `%`, `_`, or itself.
- **`SUBSTR`** with a constant start below 1 or a negative length, a
  float for either, and, with PostgreSQL a target, a constant past 32
  bits, which its `SUBSTR` refuses.
- **An aggregate inside an aggregate.**

Narrower [targets](query.temper.md#querybuilder) relax the checks that
are there because databases differ, when the targets left all read the
construct alike; the traps (`NULL` that never matches, `ESCAPE`
misused, and aggregates in aggregates) apply to every target. Each
rule gives a letter per profile, in the order `sqlite`, `postgres`,
`mysql`, `mysqlNoBackslashEscapes`, and `duckdb`; profiles with the
same letter read it alike, and the check applies only to targets with
different letters. A `?` means the profile's own databases read it
differently, so the check applies wherever that profile is a target,
even alone. Kinds that databases convert differently differ
everywhere, but for the two MySQL profiles; the rest:

| Rule | Letters | Why |
| --- | --- | --- |
| `/` without a float | `aabbc` | SQLite and PostgreSQL divide integers to an integer |
| A boolean in `\|\|` | `abaab` | `1` in SQLite and MySQL, `true` in the others |
| `LIKE` without `ESCAPE`, on a value or a `\` | `abb?a` | `\` escapes in PostgreSQL, MySQL, and MariaDB, but not in SQLite and DuckDB; under `NO_BACKSLASH_ESCAPES`, MariaDB's still does and MySQL's doesn't |
| `SUBSTR` start below 1 or length below 0 | `abcca` | SQLite and DuckDB agree |
| A subnormal float value | `aa??a` | Outside the range MySQL's manual gives `DOUBLE` |

    let ruleKinds = "abccd";
    let ruleDivision = "aabbc";
    let ruleBooleanText = "abaab";
    let ruleLikeEscape = "abb?a";
    let ruleSubstr = "abcca";
    let ruleSubnormal = "aa??a";

The smallest normal float, and the 32-bit integers' bounds.

    let smallestNormal = 2.2250738585072014e-308;
    let minInt32 = -2147483648i64;
    let maxInt32 = 2147483647i64;

The kinds:

    let kindUnknown = 0;
    let kindNull = 1;
    let kindBoolean = 2;
    let kindInteger = 3;
    let kindFloat = 4;
    let kindText = 5;

The checker takes the template's holes, as a `QueryParam` or a
`QueryName` each, and the target databases, which the statement checks
need.

    class CommonChecker(
      public lexer: CommonLexer,
      public holes: List<QueryPart>,
      public targets: List<Dialect>,
    ) {
      // Aggregates around the expression being checked.
      public var aggregates: Int = 0;
      // Subqueries in expressions around it, whose names could be an
      // outer query's columns.
      public var subqueries: Int = 0;
      public var problem: String? = null;

`check` gives an expression's kind, or null with `problem`.

      public check(e: CommonExpr): Int? {
        when (e) {
          is LiteralExpr -> do {
            let literal = e.literal;
            if (literal == literalInteger) {
              kindInteger
            } else if (literal == literalDecimal) {
              kindFloat
            } else if (literal == literalString) {
              kindText
            } else if (literal == literalNull) {
              kindNull
            } else {
              kindBoolean
            }
          };
          is ValueExpr -> value(e) ?? return null;
          is SubqueryExpr -> new StatementChecker(this).single(e.query) ?? return null;
          is ExistsExpr -> do {
            new StatementChecker(this).subquery(e.query.query) ?? return null;
            kindBoolean
          };
          is UnaryExpr -> do {
            let k = check(e.operand) ?? return null;
            if (e.op == opNot) {
              condition(k, e.operand) || return null;
              kindBoolean
            } else {
              arithmetic(k, e.operand) || return null;
              constant(e) || return null;
              if (k == kindInteger || k == kindFloat) { k } else { kindUnknown }
            }
          };
          is BinaryExpr -> binary(e) ?? return null;
          is ChainExpr -> chain(e) ?? return null;
          is IsNullExpr -> do {
            check(e.operand) ?? return null;
            kindBoolean
          };
          is InListExpr -> do {
            let k = check(e.operand) ?? return null;
            let items = e.items;
            for (let item of items) {
              if (isLiteral(item, literalNull)) { fail("NULL in an IN list never matches; use IS NULL", item.at) || return null; }
              if (isNullValue(item)) { fail("a null value in an IN list never matches; use IS NULL", item.at) || return null; }
              compare(k, (check(item) ?? return null), item.at) || return null;
            }
            kindBoolean
          };
          is InQueryExpr -> do {
            let k = check(e.operand) ?? return null;
            let query = e.query;
            compare(k, (check(query) ?? return null), query.at) || return null;
            new StatementChecker(this).inSubquery(query.query) || return null;
            kindBoolean
          };
          is BetweenExpr -> do {
            let k = check(e.operand) ?? return null;
            compare(k, (check(e.low) ?? return null), e.low.at) || return null;
            compare(k, (check(e.high) ?? return null), e.high.at) || return null;
            kindBoolean
          };
          is LikeExpr -> like(e) ?? return null;
          is CaseExpr -> caseKind(e) ?? return null;
          is CastExpr -> cast(e) ?? return null;
          is CallExpr -> call(e) ?? return null;
          else -> kindUnknown;
        }
      }

`value` checks a value hole's value, and gives its kind: a float must
be finite (SQLite reads NaN as `NULL`, and MySQL takes neither NaN nor
the infinities), and, with a MySQL profile a target, not subnormal,
since MySQL's `DOUBLE` leaves those out of its range; text can't hold
NUL (PostgreSQL refuses it, and SQLite's functions stop there) or lone
surrogates, which have no UTF-8 form.

      private value(e: ValueExpr): Int? {
        let v = holeValue(e.hole);
        if (v is SqlFloat) {
          let x = v.value;
          if (x - x != 0.0) {
            fail("infinite or NaN float value; SQLite reads NaN as NULL, and MySQL takes neither; bind NULL instead", e.at) || return null;
          }
          if (!isFloatZero(x) && x < smallestNormal && x > -smallestNormal && varies(ruleSubnormal)) {
            fail("subnormal float value, outside MySQL's DOUBLE range; bind 0.0 instead", e.at) || return null;
          }
        } else if (v is SqlText) {
          let text = v.value;
          for (var i = String.begin; text.hasIndex(i); i = text.next(i)) {
            let c = text[i];
            if (c == 0) {
              fail("NUL in a text value; PostgreSQL refuses it, and SQLite's functions stop there; remove it", e.at) || return null;
            }
            if (c >= 0xD800 && c <= 0xDFFF) { fail("lone surrogate in a text value, which has no UTF-8 form", e.at) || return null; }
          }
        }
        valueKind(e.hole)
      }

      public valueKind(hole: Int): Int {
        let value = holeValue(hole);
        when (value) {
          is SqlText -> kindText;
          is SqlInt -> kindInteger;
          is SqlFloat -> kindFloat;
          is SqlBool -> kindBoolean;
          else -> kindUnknown;
        }
      }

`holeValue` is a value hole's value, and `nameText` a name's text,
written or from its hole.

      public holeValue(hole: Int): SqlValue? {
        if (hole < 0 || hole >= holes.length) { return null; }
        let part = holes[hole];
        if (part is QueryParam) { part.value } else { null }
      }

      public nameText(n: CommonName): String {
        if (n.hole >= 0 && n.hole < holes.length) {
          let part = holes[n.hole];
          if (part is QueryName) { return part.name.name; }
        }
        lexer.nameValue(n.token)
      }

Comparisons and arithmetic.

      private binary(e: BinaryExpr): Int? {
        let op = e.op;
        let left = check(e.left) ?? return null;
        let right = check(e.right) ?? return null;
        if (op >= opEq && op <= opGe) {
          if (isLiteral(e.left, literalNull) || isLiteral(e.right, literalNull)) {
            let shown = lexer.tokenText(e.at);
            let hint = if (op == opEq) { "; use IS NULL" } else if (op == opNe) { "; use IS NOT NULL" } else { "" };
            fail("${shown} NULL is never true${hint}", e.at) || return null;
          }
          if (isNullValue(e.left) || isNullValue(e.right)) {
            let shown = lexer.tokenText(e.at);
            let hint = if (op == opEq) { "; use IS NULL" } else if (op == opNe) { "; use IS NOT NULL" } else { "" };
            fail("${shown} with a null value is never true${hint}", e.at) || return null;
          }
          compare(left, right, e.at) || return null;
          return kindBoolean;
        }
        arithmetic(left, e.left) || return null;
        arithmetic(right, e.right) || return null;
        let float = left == kindFloat || right == kindFloat;
        if (op == opDiv || op == opMod) {
          if (op == opDiv && !float && varies(ruleDivision)) {
            fail("/ without a float operand; databases divide integers differently", e.at) || return null;
          }
          if (op == opMod && float && varies(ruleKinds)) { fail("% of a float; SQLite truncates it to an integer", e.at) || return null; }
          if (isZero(e.right) && varies(ruleKinds)) { fail("${opTexts[op]} by zero; databases differ", e.at) || return null; }
        }
        constant(e) || return null;
        if (op == opDiv || float) {
          let x = floatOf(e);
          if (x != null && x - x != 0.0 && varies(ruleKinds)) {
            fail("constant arithmetic gives infinity or NaN; databases differ", e.at) || return null;
          }
        }
        if (op == opDiv || float) {
          kindFloat
        } else if (left == kindInteger && right == kindInteger) {
          kindInteger
        } else {
          kindUnknown
        }
      }

`AND`, `OR`, and `||`.

      private chain(e: ChainExpr): Int? {
        let operands = e.operands;
        for (let operand of operands) {
          let k = check(operand) ?? return null;
          if (e.op != opConcat) {
            condition(k, operand) || return null;
          } else if (k == kindBoolean && varies(ruleBooleanText)) {
            fail("a boolean in ||; databases write booleans differently", operand.at) || return null;
          } else if (k == kindFloat && varies(ruleKinds)) {
            fail("a float in ||; databases write floats differently", operand.at) || return null;
          }
        }
        if (e.op == opConcat) { kindText } else { kindBoolean }
      }

      private like(e: LikeExpr): Int? {
        textual((check(e.operand) ?? return null), e.operand, "LIKE") || return null;
        textual((check(e.pattern) ?? return null), e.pattern, "LIKE") || return null;
        let pattern = e.pattern;
        let escape = e.escape;
        let literal: String? = if (pattern is LiteralExpr && pattern.literal == literalString) {
          lexer.stringValue(pattern.at)
        } else {
          null
        };
        if (escape != null) {
          escaped(escape, literal ?? valueText(pattern), pattern) || return null;
        } else if (varies(ruleLikeEscape)) {
          if (literal == null) {
            fail("LIKE without ESCAPE takes only a literal pattern", pattern.at) || return null;
          } else if (hasCodePoint(literal, char'\\')) {
            fail("\\ in a LIKE pattern without ESCAPE; databases differ", pattern.at) || return null;
          }
        }
        kindBoolean
      }

`escaped` checks an `ESCAPE` string, and a pattern's escapes, if it's
a literal or a value.

      private escaped(escape: CommonToken, literal: String?, pattern: CommonExpr): Boolean {
        let esc = lexer.stringValue(escape);
        let c = if (esc.isEmpty) { -1 } else { esc[String.begin] };
        if (c < 0 || esc.next(String.begin) < esc.end) { fail("ESCAPE takes one character", escape) || return false; }
        if (c == char'\'' || c == char'%' || c == char'_') {
          fail("${shown(c)} can't be the escape character", escape) || return false;
        }
        if (literal != null) {
          var i = String.begin;
          while (literal.hasIndex(i)) {
            if (literal[i] == c) {
              let next = literal.next(i);
              let d = if (literal.hasIndex(next)) { literal[next] } else { -1 };
              if (d != char'%' && d != char'_' && d != c) {
                fail("escape character not before %, _, or itself", pattern.at) || return false;
              }
              i = next;
            }
            i = literal.next(i);
          }
        }
        true
      }

      private caseKind(e: CaseExpr): Int? {
        let subject = e.subject;
        let subjectKind = if (subject != null) { (check(subject) ?? return null) } else { kindUnknown };
        let whens = e.whens;
        let thens = e.thens;
        let kinds = new ListBuilder<Int>();
        let results = new ListBuilder<CommonExpr>();
        for (var i = 0; i < whens.length; i += 1) {
          let w = whens[i];
          if (subject != null) {
            if (isLiteral(w, literalNull)) { fail("WHEN NULL never matches; use WHEN x IS NULL", w.at) || return null; }
            if (isNullValue(w)) { fail("WHEN with a null value never matches; use WHEN x IS NULL", w.at) || return null; }
            compare(subjectKind, (check(w) ?? return null), w.at) || return null;
          } else {
            condition((check(w) ?? return null), w) || return null;
          }
          kinds.add(check(thens[i]) ?? return null);
          results.add(thens[i]);
        }
        let otherwise = e.otherwise;
        if (otherwise != null) {
          kinds.add(check(otherwise) ?? return null);
          results.add(otherwise);
        }
        mixed(kinds, results, "CASE")
      }

      private cast(e: CastExpr): Int? {
        let k = check(e.operand) ?? return null;
        let target = e.target;
        let differ = varies(ruleKinds);
        if (k == kindBoolean && differ) { fail("CAST of a boolean; databases convert booleans differently", e.at) || return null; }
        if (k == kindFloat && target == castInteger && differ) {
          fail("CAST of a float to INTEGER; SQLite truncates, the others round", e.at) || return null;
        }
        if (k == kindFloat && target == castText && differ) {
          fail("CAST of a float to TEXT; databases write floats differently", e.at) || return null;
        }
        let operand = e.operand;
        if (operand is LiteralExpr && operand.literal == literalString && target != castText && differ) {
          if (!plainNumber(lexer.stringValue(operand.at), target == castDouble)) {
            fail("CAST of a string that isn't a plain number", e.at) || return null;
          }
        }
        constant(e) || return null;
        if (target == castInteger) { kindInteger } else if (target == castDouble) { kindFloat } else { kindText }
      }

      private call(e: CallExpr): Int? {
        let callee = e.callee;
        let args = e.args;
        let name = functionNames[callee];
        let aggregate = CallExpr.isAggregate(callee);
        if (aggregate) {
          if (aggregates > 0) { fail("aggregate inside an aggregate", e.at) || return null; }
          aggregates += 1;
        }
        let kinds = new ListBuilder<Int>();
        let exprs = new ListBuilder<CommonExpr>();
        for (let arg of args) {
          kinds.add(check(arg) ?? return null);
          exprs.add(arg);
        }
        if (aggregate) { aggregates -= 1; }
        if (callee == fnCount) { return kindInteger; }
        if (callee == fnCoalesce) { return mixed(kinds, exprs, name); }
        let first = kinds[0];
        if (callee == fnNullif) {
          compare(first, kinds[1], args[1].at) || return null;
          return known(first);
        }
        if (callee == fnMin || callee == fnMax) {
          if (first == kindBoolean && varies(ruleKinds)) { fail("a boolean in ${name}", args[0].at) || return null; }
          return known(first);
        }
        if (callee == fnAbs || callee == fnAvg || callee == fnSum) {
          numeric(first, args[0], name) || return null;
          if (callee == fnAbs) { constant(e) || return null; }
          return if (callee == fnAvg || first == kindFloat) {
            kindFloat
          } else if (callee == fnAbs && first == kindInteger) {
            kindInteger
          } else {
            kindUnknown
          };
        }
        textual(first, args[0], name) || return null;
        if (callee == fnReplace) {
          textual(kinds[1], args[1], name) || return null;
          textual(kinds[2], args[2], name) || return null;
        }
        if (callee == fnSubstr) {
          for (var i = 1; i < args.length; i += 1) {
            let k = kinds[i];
            if (k != kindInteger && k != kindUnknown && k != kindNull && varies(ruleKinds)) {
              fail("${described(k)} in SUBSTR", args[i].at) || return null;
            }
          }
          let start = constantOf(args[1], lexer, holes);
          let below = start.kind == constantInteger && start.integer < 1i64;
          if ((literalSign(args[1]) <= 0 || below) && varies(ruleSubstr)) {
            fail("SUBSTR start below 1; databases differ", args[1].at) || return null;
          }
          if (args.length > 2) {
            let length = constantOf(args[2], lexer, holes);
            let negative = length.kind == constantInteger && length.integer < 0i64;
            if ((literalSign(args[2]) < 0 || negative) && varies(ruleSubstr)) {
              fail("SUBSTR length below 0; databases differ", args[2].at) || return null;
            }
          }
          for (var i = 1; i < args.length; i += 1) {
            let k = constantOf(args[i], lexer, holes);
            let wide = k.kind == constantInteger && (k.integer < minInt32 || k.integer > maxInt32);
            if (wide && hasTarget("postgres")) {
              let which = if (i == 1) { "start" } else { "length" };
              fail("SUBSTR ${which} past 32 bits; PostgreSQL refuses it", args[i].at) || return null;
            }
          }
        }
        if (callee == fnLength) { kindInteger } else { kindText }
      }

### Kinds

      public condition(k: Int, e: CommonExpr): Boolean {
        if ((k == kindInteger || k == kindFloat || k == kindText) && varies(ruleKinds)) {
          fail("${described(k)} where a condition goes", e.at) || return false;
        }
        true
      }

      private arithmetic(k: Int, e: CommonExpr): Boolean {
        if ((k == kindBoolean || k == kindText) && varies(ruleKinds)) { fail("${described(k)} in arithmetic", e.at) || return false; }
        true
      }

      private numeric(k: Int, e: CommonExpr, name: String): Boolean {
        if ((k == kindBoolean || k == kindText) && varies(ruleKinds)) { fail("${described(k)} in ${name}", e.at) || return false; }
        true
      }

      private textual(k: Int, e: CommonExpr, name: String): Boolean {
        if ((k == kindBoolean || k == kindInteger || k == kindFloat) && varies(ruleKinds)) {
          fail("${described(k)} in ${name}", e.at) || return false;
        }
        true
      }

      private compare(a: Int, b: Int, at: CommonToken): Boolean {
        let x = family(a);
        let y = family(b);
        if (x != 0 && y != 0 && x != y && varies(ruleKinds)) { fail("comparing ${described(a)} with ${described(b)}", at) || return false; }
        true
      }

`mixed` is the kind of results that may be any of several, as `CASE`
and `COALESCE` give, refusing kinds that differ.

      private mixed(kinds: ListBuilder<Int>, exprs: ListBuilder<CommonExpr>, name: String): Int? {
        var first = kindNull;
        var result = kindNull;
        for (var i = 0; i < kinds.length; i += 1) {
          let k = kinds[i];
          let f = family(k);
          if (f != 0) {
            let g = family(first);
            if (g == 0) {
              first = k;
            } else if (g != f && varies(ruleKinds)) {
              fail("${name} mixes ${described(first)} and ${described(k)}", exprs[i].at) || return null;
            }
          }
          result = if (result == kindNull) {
            k
          } else if (k == kindNull || k == result) {
            result
          } else if (f == 1 && family(result) == 1) {
            kindFloat
          } else {
            kindUnknown
          };
        }
        result
      }

      public fail(message: String, at: CommonToken): Boolean {
        problem = lexer.located(message, at.line, at.column, at.offset);
        false
      }

`varies` says whether the targets read something differently, by its
rule's letters, or a target's own databases do, by its `?`.

      public varies(rule: String): Boolean {
        var seen = -1;
        for (let d of targets) {
          let letter = ruleLetter(rule, d);
          if (letter == char'?') {
            return true;
          } else if (seen < 0) {
            seen = letter;
          } else if (letter != seen) {
            return true;
          }
        }
        false
      }

`hasTarget` says whether a database, by its lexing name, is a target.

      public hasTarget(lexing: String): Boolean {
        for (let d of targets) {
          if (lexingName(d) == lexing) { return true; }
        }
        false
      }

A kind's family, where integers and floats are both numbers, or 0 for
unknown and `NULL`.

      private family(k: Int): Int {
        if (k == kindInteger || k == kindFloat) {
          1
        } else if (k == kindText) {
          2
        } else if (k == kindBoolean) {
          3
        } else {
          0
        }
      }

      private known(k: Int): Int { if (k == kindNull) { kindUnknown } else { k } }

      public described(k: Int): String {
        if (k == kindText) {
          "text"
        } else if (k == kindBoolean) {
          "a boolean"
        } else if (k == kindFloat) {
          "a float"
        } else {
          "a number"
        }
      }

      private isLiteral(e: CommonExpr, literal: Int): Boolean {
        e is LiteralExpr && e.literal == literal
      }

`isNullValue` is whether an expression is a hole holding a null value.

      private isNullValue(e: CommonExpr): Boolean {
        e is ValueExpr && holeValue(e.hole) is SqlNull
      }

`isZero` is whether an expression is a constant zero: a literal, or a
value or arithmetic on them, as `floatOf` reads it.

      private isZero(e: CommonExpr): Boolean {
        if (literalSign(e) == 0) { return true; }
        let x = floatOf(e);
        if (x != null) { isFloatZero(x) } else { false }
      }

`floatOf` is a constant's value read as a float, or null if it isn't
one: number literals and values, and `+`, `-`, `*`, `/`, signs, `ABS`,
and casts to a number, of those, and `%` of integers. It's only for zero divisors
and results past a float's range, so a decimal's rounding doesn't
matter.

      private floatOf(e: CommonExpr): Float64? {
        let k = constantOf(e, lexer, holes);
        if (k.kind == constantInteger) { return k.integer.toFloat64Unsafe(); }
        if (k.kind == constantFloat) { return k.float; }
        when (e) {
          is LiteralExpr -> if (e.literal == literalDecimal) { decimalFloat(e.at) } else { null };
          is UnaryExpr -> do {
            if (e.op == opNot) { return null; }
            let x = floatOf(e.operand);
            if (x == null) { null } else if (e.op == opPos) { x } else { -x }
          };
          is BinaryExpr -> do {
            let op = e.op;
            if (op != opAdd && op != opSub && op != opMul && op != opDiv) { return null; }
            let a = floatOf(e.left);
            let b = floatOf(e.right);
            if (a == null || b == null) { return null; }
            floatArithmetic(op, a, b)
          };
          is CastExpr -> if (e.target == castText) { null } else { floatOf(e.operand) };
          is CallExpr -> do {
            if (e.callee != fnAbs || e.args.length != 1) { return null; }
            let x = floatOf(e.args[0]);
            if (x == null) { null } else if (x < 0.0) { -x } else { x }
          };
          else -> null;
        }
      }

`floatArithmetic` works out `+`, `-`, `*`, or `/` of two floats, or
null for a division by zero.

      private floatArithmetic(op: Int, a: Float64, b: Float64): Float64? {
        if (op == opAdd) {
          a + b
        } else if (op == opSub) {
          a - b
        } else if (op == opMul) {
          a * b
        } else if (isFloatZero(b)) {
          null
        } else {
          a / b
        }
      }

`decimalFloat` reads a decimal literal as a float, roughly.

      private decimalFloat(t: CommonToken): Float64 {
        let text = lexer.runs[t.run];
        var x = 0.0;
        var scale = 1.0;
        var point = false;
        for (var i = t.begin; i < t.end; i = text.next(i)) {
          let c = text[i];
          if (c == char'.') {
            point = true;
          } else {
            let d = (c - char'0').toFloat64();
            if (point) {
              scale = scale * 0.1;
              x = x + d * scale;
            } else {
              x = x * 10.0 + d;
            }
          }
        }
        x
      }

`valueText` is a value hole's text, or null if it holds anything else.

      private valueText(e: CommonExpr): String? {
        if (e is ValueExpr) {
          let v = holeValue(e.hole);
          if (v is SqlText) { return v.value; }
        }
        null
      }

`literalSign` is a literal number's sign, with its `-` or `+`: -1, 0,
or 1, or 2 for anything else.

      private literalSign(e: CommonExpr): Int {
        when (e) {
          is UnaryExpr -> do {
            if (e.op == opNot) { return 2; }
            let sign = literalSign(e.operand);
            if (sign == 2 || e.op == opPos) { sign } else { -sign }
          };
          is LiteralExpr -> do {
            if (e.literal != literalInteger && e.literal != literalDecimal) { return 2; }
            let t = e.at;
            let text = lexer.runs[t.run];
            var sign = 0;
            for (var i = t.begin; i < t.end; i = text.next(i)) {
              let c = text[i];
              if (c >= char'1' && c <= char'9') { sign = 1; }
            }
            sign
          };
          else -> 2;
        }
      }

Whether a string is a plain number: an optional `-`, then digits, and
for a `DOUBLE`, maybe a point and more digits; at most 18 digits for an
`INTEGER`.

      private plainNumber(s: String, decimal: Boolean): Boolean {
        var i = String.begin;
        if (s.hasIndex(i) && s[i] == char'-') { i = s.next(i); }
        var digits = 0;
        var point = false;
        var after = 0;
        while (s.hasIndex(i)) {
          let c = s[i];
          if (isDigit(c)) {
            if (point) { after += 1; } else { digits += 1; }
          } else if (c == char'.' && decimal && !point) {
            point = true;
          } else {
            return false;
          }
          i = s.next(i);
        }
        digits > 0 && (!point || after > 0) && (decimal || digits <= 18)
      }

`constant` refuses arithmetic on constants whose result no database
can hold alike, wherever it is: an integer past 64 bits, which SQLite
turns into a float, DuckDB widens or refuses, and the others refuse;
or a float that isn't finite, which SQLite and DuckDB give and the
others refuse.

      private constant(e: CommonExpr): Boolean {
        let k = constantOf(e, lexer, holes);
        if (k.kind == constantOverflow) {
          fail("constant arithmetic overflows a 64-bit integer; databases differ", e.at) || return false;
        } else if (k.kind == constantNotFinite) {
          fail("constant arithmetic gives infinity or NaN; databases differ", e.at) || return false;
        }
        true
      }
    }

## Constants

Every value is known when the query is built, so Wherewith works out
the negation of a constant itself, and rendering writes or binds the
result: `-(-1)` is written `1`, and `-${v}` binds `v`'s negation. MySQL
types the negation of a negative constant integer as `DECIMAL` (and
MariaDB that of a negative constant expression, such as `-(1 - 2)`),
where the others give an integer, and MySQL's drivers that fill values
in client-side send `- -1` for `-${-1}`. Folding gives an integer on
every database. A negation of anything else, such as a column, stays
as written, since that's an integer everywhere.

A constant is an integer literal, an integer or float value, or `+`,
`-`, `*`, `%` (of integers, by anything but zero), a sign, `ABS`, or
`CAST(… AS INTEGER)` of an integer, applied to constants. Decimal
literals aren't, since they're exact decimals in all but SQLite,
whichever way they're negated. The arithmetic is exact, as each
database's: 64-bit integers, refused where they'd overflow, and
floats, refused where they aren't finite. A float result of zero is
bound as `0.0`, since databases keep a `-0.0` differently (SQLite
negates `0.0` to `0.0`, DuckDB to `-0.0`).

    let constantNone = 0;
    let constantInteger = 1;
    let constantFloat = 2;
    let constantOverflow = 3;
    let constantNotFinite = 4;

`bound` says whether a value went into it, so rendering binds it
rather than writing it.

    class Constant(public kind: Int, public integer: Int64, public float: Float64, public bound: Boolean) {
      public get isNumber(): Boolean { kind == constantInteger || kind == constantFloat }

      public get asFloat(): Float64 {
        if (kind == constantInteger) { integer.toFloat64Unsafe() } else { float }
      }
    }

    let noConstant(): Constant { new Constant(constantNone, 0i64, 0.0, false) }

    let integerConstant(n: Int64, bound: Boolean): Constant { new Constant(constantInteger, n, 0.0, bound) }

    let floatConstant(x: Float64, bound: Boolean): Constant {
      // Finite floats less themselves are 0.0; infinities and NaN aren't.
      if (x - x != 0.0) { return new Constant(constantNotFinite, 0i64, 0.0, bound); }
      new Constant(constantFloat, 0i64, x, bound)
    }

`isFloatZero` is whether a float is either zero, since Temper's `==`
tells `0.0` and `-0.0` apart.

    let isFloatZero(x: Float64): Boolean { x == 0.0 || x == -0.0 }

    let overflowed(bound: Boolean): Constant { new Constant(constantOverflow, 0i64, 0.0, bound) }

    let minInt64 = -0x8000_0000_0000_0000_i64;
    let maxInt64 = 0x7FFF_FFFF_FFFF_FFFF_i64;

`constantOf` is an expression's value, if it's a constant, or a kind
saying it isn't, or overflows.

    let constantOf(e: CommonExpr, lexer: CommonLexer, holes: List<QueryPart>): Constant {
      when (e) {
        is LiteralExpr -> if (e.literal == literalInteger) {
          integerConstant(literalInt64(lexer, e.at), false)
        } else {
          noConstant()
        };
        is ValueExpr -> do {
          let hole = e.hole;
          let part = if (hole >= 0 && hole < holes.length) { holes[hole] } else { null };
          let value = if (part is QueryParam) { part.value } else { null };
          when (value) {
            is SqlInt -> integerConstant(value.value, true);
            is SqlFloat -> floatConstant(value.value, true);
            else -> noConstant();
          }
        };
        is UnaryExpr -> do {
          if (e.op == opNot) { return noConstant(); }
          let x = constantOf(e.operand, lexer, holes);
          if (e.op == opPos || !x.isNumber) { return x; }
          if (x.kind == constantFloat) { return floatConstant(-x.float, x.bound); }
          if (x.integer == minInt64) { return overflowed(x.bound); }
          integerConstant(-x.integer, x.bound)
        };
        is BinaryExpr -> do {
          let op = e.op;
          if (op != opAdd && op != opSub && op != opMul && op != opMod) { return noConstant(); }
          let x = constantOf(e.left, lexer, holes);
          if (!x.isNumber) { return x; }
          let y = constantOf(e.right, lexer, holes);
          if (!y.isNumber) { return y; }
          constantArithmetic(op, x, y)
        };
        is CastExpr -> do {
          let x = constantOf(e.operand, lexer, holes);
          if (e.target == castInteger && x.kind != constantFloat) { x } else { noConstant() }
        };
        is CallExpr -> do {
          if (e.callee != fnAbs || e.args.length != 1) { return noConstant(); }
          let x = constantOf(e.args[0], lexer, holes);
          if (x.kind == constantFloat) {
            floatConstant(if (x.float < 0.0) { -x.float } else { x.float }, x.bound)
          } else if (x.kind == constantInteger && x.integer < 0i64) {
            if (x.integer == minInt64) { overflowed(x.bound) } else { integerConstant(-x.integer, x.bound) }
          } else {
            x
          }
        };
        else -> noConstant();
      }
    }

`constantArithmetic` works out `+`, `-`, `*`, or `%` of two numbers,
checking integers for overflow before it could happen, since Temper's
integers wrap.

    let constantArithmetic(op: Int, x: Constant, y: Constant): Constant {
      let bound = x.bound || y.bound;
      if (x.kind == constantFloat || y.kind == constantFloat) {
        if (op == opMod) { return noConstant(); }
        let a = x.asFloat;
        let b = y.asFloat;
        return floatConstant(if (op == opAdd) { a + b } else if (op == opSub) { a - b } else { a * b }, bound);
      }
      let a = x.integer;
      let b = y.integer;
      if (op == opAdd) {
        if ((b > 0i64 && a > maxInt64 - b) || (b < 0i64 && a < minInt64 - b)) { return overflowed(bound); }
        integerConstant(a + b, bound)
      } else if (op == opSub) {
        if ((b < 0i64 && a > maxInt64 + b) || (b > 0i64 && a < minInt64 + b)) { return overflowed(bound); }
        integerConstant(a - b, bound)
      } else if (op == opMul) {
        if (multiplyOverflows(a, b)) { return overflowed(bound); }
        integerConstant(a * b, bound)
      } else if (b == 0i64) {
        noConstant()
      } else if (b == -1i64) {
        integerConstant(0i64, bound)
      } else {
        // Neither divides by zero.
        integerConstant(a % b, bound)
      }
    }

    let multiplyOverflows(a: Int64, b: Int64): Boolean {
      if (a == 0i64 || b == 0i64) { return false; }
      if (a > 0i64) {
        if (b > 0i64) { a > maxInt64 / b } else { b < minInt64 / a }
      } else if (b > 0i64) {
        a < minInt64 / b
      } else {
        b < maxInt64 / a
      }
    }

`literalInt64` is an integer literal's value, which the lexer has
checked fits.

    let literalInt64(lexer: CommonLexer, t: CommonToken): Int64 {
      let text = lexer.runs[t.run];
      var n = 0i64;
      for (var i = t.begin; i < t.end; i = text.next(i)) {
        n = n * 10i64 + (text[i] - char'0').toInt64();
      }
      n
    }

## Printing

The printer writes a tree as canonical common SQL: keywords and
functions in capitals, names bare where they can be and quoted
otherwise, integers without leading zeros, and only the parentheses
the grammar needs. With `explicit`, it puts every operand that's an
operator expression in parentheses, which shows the tree's shape.
Holes stay holes: the result is a template, its runs of text between
them. The [statement printer](common-statements.temper.md) writes
through it.

With a `target`, it writes for that database instead, as
[rendering](common-rendering.temper.md) says: explicit parentheses
(but none around the operands of `AND` and `OR`), every name quoted,
and the target's own pieces where databases differ, with the
negation of a constant [folded](#constants). `values` are the
template's holes, for their types, and `problem` says what it couldn't
write, such as a name the target refuses in a query made unchecked.
A template's holes number `values` and then `folded`, the values
folding made.

    class CommonTemplate(public runs: List<String>, public holes: List<Int>) {}

    class CommonPrinter(public lexer: CommonLexer, public explicit: Boolean) {
      private runs: ListBuilder<String> = new ListBuilder<String>();
      private holes: ListBuilder<Int> = new ListBuilder<Int>();
      private var out: StringBuilder = new StringBuilder();
      public var target: CommonTarget? = null;
      public var values: List<QueryPart> = new ListBuilder<QueryPart>().toList();
      public folded: ListBuilder<QueryPart> = new ListBuilder<QueryPart>();
      public var problem: String? = null;
      // Subqueries in expressions around what's being written.
      public var subqueries: Int = 0;

      public print(e: CommonExpr): CommonTemplate {
        write(e, 0);
        finish()
      }

      public printStatement(s: CommonStatement): CommonTemplate {
        new StatementPrinter(this).statement(s);
        finish()
      }

      private finish(): CommonTemplate {
        runs.add(out.toString());
        out = new StringBuilder();
        new CommonTemplate(runs.toList(), holes.toList())
      }

      public text(s: String): Void { out.append(s); }

      public fail(message: String): Void {
        if (problem == null) { problem = message; }
      }

`write` writes an expression where the grammar needs at least `level`,
in parentheses if it has less.

      public write(e: CommonExpr, level: Int): Void {
        let k = fold(e);
        let own = if (k == null) {
          levelOf(e)
        } else if (!k.bound && k.integer < 0i64) {
          levelUnary
        } else {
          levelPrimary
        };
        let paren = own < level || (explicit && level > 1 && own < levelPrimary);
        if (paren) { out.append("("); }
        node(e);
        if (paren) { out.append(")"); }
      }

      private node(e: CommonExpr): Void {
        let k = fold(e);
        if (k != null) {
          constant(k);
          return;
        }
        when (e) {
          is LiteralExpr -> literal(e);
          is ValueExpr -> hole(e.hole);
          is ColumnExpr -> do {
            let table = e.table;
            if (table != null) {
              name(table);
              out.append(".");
            }
            name(e.column);
          };
          is SubqueryExpr -> do {
            out.append("(");
            subqueries += 1;
            new StatementPrinter(this).select(e.query);
            subqueries -= 1;
            out.append(")");
          };
          is ExistsExpr -> do {
            out.append("EXISTS ");
            node(e.query);
          };
          is UnaryExpr -> do {
            let op = e.op;
            if (op == opNot) {
              out.append("NOT ");
              write(e.operand, levelNot);
            } else {
              out.append(opTexts[op]);
              // A space keeps `- -x` from starting a comment.
              let operand = e.operand;
              if (operand is UnaryExpr && operand.op != opNot && !explicit) { out.append(" "); }
              typed(operand, [], levelUnary, "BIGINT");
            }
          };
          is BinaryExpr -> do {
            let level = levelOf(e);
            let comparing = level == levelPredicate;
            let fallback = if (comparing) { "TEXT" } else { "BIGINT" };
            typed(e.left, [e.right], if (comparing) { levelConcat } else { level }, fallback);
            out.append(" ${opTexts[e.op]} ");
            typed(e.right, [e.left], if (comparing) { levelConcat } else { level + 1 }, fallback);
          };
          is ChainExpr -> do {
            let t = target;
            let concatFor = if (e.op == opConcat) { t } else { null };
            if (concatFor != null) {
              concat(e, concatFor);
            } else {
              let level = if (e.op == opConcat) { levelUnary } else { levelOf(e) + 1 };
              let joiner = " ${opTexts[e.op]} ";
              var first = true;
              for (let operand of e.operands) {
                if (!first) { out.append(joiner); }
                first = false;
                if (t != null) { loose(operand); } else { write(operand, level); }
              }
            }
          };
          is IsNullExpr -> do {
            typed(e.operand, [], levelConcat, "TEXT");
            out.append(if (e.negated) { " IS NOT NULL" } else { " IS NULL" });
          };
          is InListExpr -> do {
            let items = e.items;
            let type = castType(e.operand, items, true, "TEXT");
            if (type.isEmpty) { write(e.operand, levelConcat); } else { castValue(valueHole(e.operand), type); }
            out.append(if (e.negated) { " NOT IN (" } else { " IN (" });
            var first = true;
            for (let item of items) {
              if (!first) { out.append(", "); }
              first = false;
              typed(item, [e.operand], 0, "TEXT");
            }
            out.append(")");
          };
          is InQueryExpr -> do {
            write(e.operand, levelConcat);
            out.append(if (e.negated) { " NOT IN " } else { " IN " });
            node(e.query);
          };
          is BetweenExpr -> do {
            // PostgreSQL reads `a BETWEEN b AND c` as `a >= b AND a <= c`,
            // so `b` alone types a value `a`.
            typed(e.operand, [e.low], levelConcat, "TEXT");
            out.append(if (e.negated) { " NOT BETWEEN " } else { " BETWEEN " });
            typed(e.low, [e.operand], levelConcat, "TEXT");
            out.append(" AND ");
            typed(e.high, [e.operand], levelConcat, "TEXT");
          };
          is LikeExpr -> do {
            write(e.operand, levelConcat);
            out.append(if (e.negated) { " NOT LIKE " } else { " LIKE " });
            write(e.pattern, levelConcat);
            let escape = e.escape;
            if (escape != null) { out.append(" ESCAPE ${lexer.tokenText(escape)}"); }
          };
          is CaseExpr -> caseExpr(e);
          is CastExpr -> do {
            out.append("CAST(");
            write(e.operand, 0);
            let t = target;
            let names = if (t != null) { t.castNames } else { castNames };
            out.append(" AS ${names[e.target]})");
          };
          is CallExpr -> do {
            let callee = e.callee;
            let t = target;
            var called = functionNames[callee];
            if (t != null) {
              if (callee == fnLength) { called = t.lengthName; }
            }
            out.append("${called}(");
            if (e.distinct) { out.append("DISTINCT "); }
            let args = e.args;
            if (args.isEmpty) {
              out.append("*");
            } else if (callee == fnCoalesce) {
              group(args);
            } else if (callee == fnNullif) {
              typed(args[0], [args[1]], 0, "TEXT");
              out.append(", ");
              typed(args[1], [args[0]], 0, "TEXT");
            } else if (callee == fnAbs || callee == fnSum || callee == fnAvg) {
              typed(args[0], [], 0, "BIGINT");
            } else if (callee == fnMin || callee == fnMax || callee == fnCount) {
              typed(args[0], [], 0, "TEXT");
            } else if (callee == fnSubstr && t != null && t.castsUnknown) {
              substrArgs(args);
            } else {
              list(args);
            }
            out.append(")");
          };
        }
      }

`fold` is, for a target, a negation's value, if it's of a
[constant](#constants), or null to write it as it is. A constant that
overflows is a problem, which only a query made unchecked can reach.

      public fold(e: CommonExpr): Constant? {
        if (target == null || !(e is UnaryExpr && e.op == opNeg)) { return null; }
        let k = constantOf(e, lexer, values);
        if (k.kind == constantOverflow) {
          fail("constant arithmetic overflows a 64-bit integer; databases differ");
        } else if (k.kind == constantNotFinite) {
          fail("constant arithmetic gives infinity or NaN; databases differ");
        }
        if (k.isNumber) { k } else { null }
      }

`constant` writes a folded value: an integer alone, or else bound, as
a new value, which PostgreSQL gets cast to its type, since nothing
around it need give one.

      private constant(k: Constant): Void {
        if (!k.bound) {
          out.append(k.integer.toString());
          return;
        }
        let float = k.kind == constantFloat;
        let value: SqlValue = if (!float) {
          new SqlInt(k.integer)
        } else if (k.float == 0.0 || k.float == -0.0) {
          new SqlFloat(0.0)
        } else {
          new SqlFloat(k.float)
        };
        let index = values.length + folded.length;
        folded.add(new QueryParam(value));
        let t = target;
        if (t != null && t.castsUnknown) {
          castValue(index, if (float) { "DOUBLE PRECISION" } else { "BIGINT" });
        } else {
          hole(index);
        }
      }

`part` is a hole's part, among the values or those folding made. For
a target, a float zero binds as `0.0`, so a `-0.0` reads back the same
everywhere.

      public part(index: Int): QueryPart {
        if (index >= values.length) { return folded[index - values.length]; }
        let part = values[index];
        if (target != null) {
          if (part is QueryParam) {
            let v = part.value;
            // `-0.0` too, which SQLite stores as `0.0` and DuckDB keeps.
            if (v is SqlFloat) {
              if (isFloatZero(v.value)) { return new QueryParam(new SqlFloat(0.0)); }
            }
          }
        }
        part
      }

An operand of `AND` or `OR`, for a target: in parentheses only if it's
another `AND` or `OR`.

      private loose(e: CommonExpr): Void {
        let paren = levelOf(e) <= levelAnd;
        if (paren) { out.append("("); }
        node(e);
        if (paren) { out.append(")"); }
      }

`||`, for a target: `CONCAT(…)` where `||` isn't concatenation, and
for PostgreSQL, each value cast to `TEXT`, and the first operand too if
neither of the first two is text, since PostgreSQL has no `||` for two
numbers.

      private concat(e: ChainExpr, t: CommonTarget): Void {
        let operands = e.operands;
        if (t.concatCall) {
          out.append("CONCAT(");
          list(operands);
          out.append(")");
          return;
        }
        let castFirst = t.castsUnknown && !textual(operands[0]) && !textual(operands[1]);
        for (var i = 0; i < operands.length; i += 1) {
          if (i > 0) { out.append(" || "); }
          let operand = operands[i];
          let hole = if (t.castsUnknown) { valueHole(operand) } else { -1 };
          if (hole >= 0) {
            castValue(hole, "TEXT");
          } else if (i == 0 && castFirst) {
            out.append("CAST(");
            write(operand, 0);
            out.append(" AS TEXT)");
          } else {
            write(operand, levelUnary);
          }
        }
      }

Whether an expression is text, as PostgreSQL sees it: a string, a
value cast to text, a text function, a cast to `TEXT`, or `||`.

      private textual(e: CommonExpr): Boolean {
        when (e) {
          is LiteralExpr -> e.literal == literalString;
          is CallExpr -> do {
            let callee = e.callee;
            callee == fnLower || callee == fnUpper || callee == fnTrim || callee == fnReplace || callee == fnSubstr
          };
          is CastExpr -> e.target == castText;
          is ChainExpr -> e.op == opConcat;
          else -> e is ValueExpr;
        }
      }

`item` writes a `SELECT` item: for PostgreSQL, a value alone is cast to
its type, which nothing else there gives it.

      public item(e: CommonExpr): Void {
        let t = target;
        let hole = if (t != null && t.castsUnknown) { valueHole(e) } else { -1 };
        if (hole >= 0) {
          castValue(hole, valueType(hole) ?? "TEXT");
        } else {
          write(e, 0);
        }
      }

`valueHole` is a value's hole, or -1 for anything else.

      private valueHole(e: CommonExpr): Int {
        if (e is ValueExpr) { e.hole } else { -1 }
      }

`group` writes `CASE` results or `COALESCE` arguments, which
PostgreSQL gives one type, from those with a type; for PostgreSQL, a
value among them gets a cast unless another gives it its type.

      private group(items: List<CommonExpr>): Void {
        var first = true;
        for (let item of items) {
          if (!first) { out.append(", "); }
          first = false;
          typed(item, items, 0, "TEXT");
        }
      }

`typed` writes an expression where the grammar needs at least `level`,
and for PostgreSQL, a value cast to its type, as `castType` says.

      private typed(e: CommonExpr, peers: List<CommonExpr>, level: Int, fallback: String): Void {
        let type = castType(e, peers, false, fallback);
        if (type.isEmpty) { write(e, level); } else { castValue(valueHole(e), type); }
      }

`castType` is the type to cast a value to for PostgreSQL, or "" for
none. PostgreSQL types a parameter from what's beside it, its `peers`
(an operator's other operand, or the rest of a `CASE` or `COALESCE`),
and with drivers that send values untyped, such as `pg`, reads it as
text or fails when nothing there is typed; so a value gets a cast to
its own type unless a peer that isn't a value gives it that type (one
peer, or with `every`, each). A column, or anything PostgreSQL types
from one, gives a value the column's type, so a value beside one isn't
cast, keeping indexes usable, except a float, whose type a column's
may not be. A value holding null takes any type it's
given, or else the first type among its peers, or `fallback`.

      private castType(e: CommonExpr, peers: List<CommonExpr>, every: Boolean, fallback: String): String {
        let t = target;
        let hole = valueHole(e);
        if (t == null || !t.castsUnknown || hole < 0) { return ""; }
        let own = valueType(hole);
        var typedBy = every && !peers.isEmpty;
        for (let peer of peers) {
          let typing = gives(peer, own);
          if (every && !typing) { typedBy = false; }
          if (!every && typing) { typedBy = true; }
        }
        if (typedBy) { return ""; }
        if (own != null) { return own; }
        for (let peer of peers) {
          let type = typeOf(peer);
          if (!type.isEmpty && type != "?") { return type; }
        }
        fallback
      }

`gives` says whether a peer gives a value the type `own` (any type,
for null): the same type, or a column, unless the value is a float,
which an integer column would misread (`2.5` as a `BIGINT` fails).
Other values a column reads as typed drivers send them, or fail with
those drivers too, so they stay bare.

      private gives(peer: CommonExpr, own: String?): Boolean {
        if (peer is ValueExpr) { return false; }
        let type = pgType(peer);
        if (type == "?") { return own != "DOUBLE PRECISION"; }
        if (own != null) { type == own } else { !type.isEmpty }
      }

`pgType` is the type PostgreSQL gives an expression: "?" for one typed
from a column, whatever its type; "" for a value, a string, or `NULL`,
which take their type from around them; or the type's name, with
`INTEGER` for 32 bits and `NUMERIC` for decimals.

      private pgType(e: CommonExpr): String {
        let k = fold(e);
        if (k != null) {
          return if (k.kind == constantFloat) { "DOUBLE PRECISION" } else if (k.bound) { "BIGINT" } else { integerType(k.integer) };
        }
        when (e) {
          is LiteralExpr -> do {
            let literal = e.literal;
            if (literal == literalInteger) {
              integerType(literalInt64(lexer, e.at))
            } else if (literal == literalDecimal) {
              "NUMERIC"
            } else if (literal == literalTrue || literal == literalFalse) {
              "BOOLEAN"
            } else {
              ""
            }
          };
          is ValueExpr -> "";
          is ColumnExpr -> "?";
          is SubqueryExpr -> "?";
          is UnaryExpr -> if (e.op == opNot) { "BOOLEAN" } else { typeOf(e.operand) };
          is BinaryExpr -> if (e.op <= opGe) { "BOOLEAN" } else { wider(typeOf(e.left), typeOf(e.right)) };
          is ChainExpr -> if (e.op == opConcat) { "TEXT" } else { "BOOLEAN" };
          is CaseExpr -> do {
            var type = "";
            for (let r of e.thens) { type = wider(type, typeOf(r)); }
            let otherwise = e.otherwise;
            if (otherwise != null) { type = wider(type, typeOf(otherwise)); }
            type
          };
          is CastExpr -> do {
            let t = target;
            if (t != null) { t.castNames[e.target] } else { "" }
          };
          is CallExpr -> callType(e);
          else -> "BOOLEAN";
        }
      }

      private callType(e: CallExpr): String {
        let callee = e.callee;
        if (callee == fnCount) { return "BIGINT"; }
        if (callee == fnLength) { return "INTEGER"; }
        let args = e.args;
        if (callee == fnCoalesce) {
          var type = "";
          for (let a of args) { type = wider(type, typeOf(a)); }
          return type;
        }
        if (callee == fnNullif || callee == fnAbs || callee == fnMin || callee == fnMax) { return typeOf(args[0]); }
        if (callee == fnSum || callee == fnAvg) {
          let type = typeOf(args[0]);
          return if (type == "?" || type == "DOUBLE PRECISION") {
            type
          } else if (callee == fnSum && type == "INTEGER") {
            "BIGINT"
          } else if (type.isEmpty) {
            ""
          } else {
            "NUMERIC"
          };
        }
        "TEXT"
      }

`typeOf` is an operand's type for the type of what holds it: as
`pgType`, but a value's own, and `TEXT` for a string.

      private typeOf(e: CommonExpr): String {
        when (e) {
          is ValueExpr -> valueType(e.hole) ?? "";
          is LiteralExpr -> if (e.literal == literalString) { "TEXT" } else { pgType(e) };
          else -> pgType(e);
        }
      }

`wider` is the type PostgreSQL gives two numbers, the wider, or the
first type known.

      private wider(a: String, b: String): String {
        if (a == "?" || b == "?") { return "?"; }
        if (a.isEmpty) { return b; }
        let x = numberRank(a);
        let y = numberRank(b);
        if (x > 0 && y > x) { b } else { a }
      }

      private numberRank(type: String): Int {
        if (type == "INTEGER") {
          1
        } else if (type == "BIGINT") {
          2
        } else if (type == "NUMERIC") {
          3
        } else if (type == "DOUBLE PRECISION") {
          4
        } else {
          0
        }
      }

      private integerType(n: Int64): String {
        if (n >= -0x8000_0000_i64 && n <= 0x7FFF_FFFF_i64) { "INTEGER" } else { "BIGINT" }
      }

`substrArgs` writes `SUBSTR`'s arguments for PostgreSQL, whose
`SUBSTR` takes only 32-bit integers, so a start or length that isn't
one, such as a `BIGINT` column or a value, is cast to `INTEGER`.

      private substrArgs(args: List<CommonExpr>): Void {
        for (var i = 0; i < args.length; i += 1) {
          if (i > 0) { out.append(", "); }
          let arg = args[i];
          let hole = valueHole(arg);
          if (i == 0 || pgType(arg) == "INTEGER") {
            write(arg, 0);
          } else if (hole >= 0) {
            castValue(hole, "INTEGER");
          } else {
            out.append("CAST(");
            write(arg, 0);
            out.append(" AS INTEGER)");
          }
        }
      }

`valueType` is the PostgreSQL type for a value's hole, or null for
`NULL`.

      private valueType(hole: Int): String? {
        if (hole < 0 || hole >= values.length) { return null; }
        let part = values[hole];
        let value = if (part is QueryParam) { part.value } else { null };
        when (value) {
          is SqlText -> "TEXT";
          is SqlInt -> "BIGINT";
          is SqlFloat -> "DOUBLE PRECISION";
          is SqlBool -> "BOOLEAN";
          else -> null;
        }
      }

      public castValue(index: Int, type: String): Void {
        out.append("CAST(");
        hole(index);
        out.append(" AS ${type})");
      }

      private caseExpr(e: CaseExpr): Void {
        out.append("CASE");
        let subject = e.subject;
        if (subject != null) {
          out.append(" ");
          // PostgreSQL reads a subject of unknown type as text.
          typed(subject, [], 0, "TEXT");
        }
        let thens = e.thens;
        let otherwise = e.otherwise;
        let results = new ListBuilder<CommonExpr>();
        for (let r of thens) { results.add(r); }
        if (otherwise != null) { results.add(otherwise); }
        let all = results.toList();
        var i = 0;
        for (let w of e.whens) {
          out.append(" WHEN ");
          if (subject != null) { typed(w, [subject], 0, "TEXT"); } else { write(w, 0); }
          out.append(" THEN ");
          typed(thens[i], all, 0, "TEXT");
          i += 1;
        }
        if (otherwise != null) {
          out.append(" ELSE ");
          typed(otherwise, all, 0, "TEXT");
        }
        out.append(" END");
      }

      private list(items: List<CommonExpr>): Void {
        var first = true;
        for (let item of items) {
          if (!first) { out.append(", "); }
          first = false;
          write(item, 0);
        }
      }

      private literal(e: LiteralExpr): Void {
        let literal = e.literal;
        if (literal == literalNull) {
          out.append("NULL");
        } else if (literal == literalTrue) {
          out.append("TRUE");
        } else if (literal == literalFalse) {
          out.append("FALSE");
        } else if (literal == literalString) {
          let t = target;
          if (t != null) {
            let value = lexer.stringValue(e.at);
            out.append(t.dialect.quoteString(value) ?? "");
            if (problem == null) {
              let found = t.dialect.stringProblem(value);
              if (found != null) { problem = "${found} for ${t.dialect.name}"; }
            }
          } else {
            out.append(lexer.tokenText(e.at));
          }
        } else {
          // Without leading zeros, but with a digit before any point.
          let t = e.at;
          let text = lexer.runs[t.run];
          var i = t.begin;
          while (text[i] == char'0') {
            let next = text.next(i);
            if (next >= t.end || !isDigit(text[next])) { break; }
            i = next;
          }
          out.appendBetween(text, i, t.end);
        }
      }

      public name(n: CommonName): Void {
        if (n.hole >= 0) {
          hole(n.hole);
          return;
        }
        nameValue(lexer.nameValue(n.token));
      }

`nameValue` writes a name's text, quoted for the target.

      public nameValue(value: String): Void {
        let t = target;
        if (t != null) {
          out.append(t.dialect.quoteName(value) ?? "");
          if (problem == null) {
            let found = t.dialect.nameProblem(value);
            if (found != null) { problem = "${found} for ${t.dialect.name}"; }
          }
        } else {
          out.append(canonicalName(value));
        }
      }

`nameText` is a name's text, written or from its hole.

      public nameText(n: CommonName): String {
        if (n.hole >= 0 && n.hole < values.length) {
          let part = values[n.hole];
          if (part is QueryName) { return part.name.name; }
        }
        lexer.nameValue(n.token)
      }

      public hole(index: Int): Void {
        runs.add(out.toString());
        out = new StringBuilder();
        holes.add(index);
      }

Precedence: how tightly each kind of expression binds.

      private levelOf(e: CommonExpr): Int {
        if (e is ChainExpr) {
          if (e.op == opOr) { levelOr } else if (e.op == opAnd) { levelAnd } else { levelConcat }
        } else if (e is UnaryExpr) {
          if (e.op == opNot) { levelNot } else { levelUnary }
        } else if (e is BinaryExpr) {
          let op = e.op;
          if (op <= opGe) {
            levelPredicate
          } else if (op == opAdd || op == opSub) {
            levelSum
          } else {
            levelProduct
          }
        } else if (
          e is IsNullExpr || e is InListExpr || e is InQueryExpr || e is BetweenExpr || e is LikeExpr
        ) {
          levelPredicate
        } else {
          levelPrimary
        }
      }

    }

`canonicalName` writes a name bare if it can be, lowercase and not a
word with a meaning, or else quoted.

    let canonicalName(value: String): String {
      if (isPlainName(value)) { value } else { "\"${replaceCodePoint(value, char'"', "\"\"")}\"" }
    }

    let isPlainName(value: String): Boolean {
      if (value.isEmpty || isDigit(value[String.begin])) { return false; }
      for (var i = String.begin; value.hasIndex(i); i = value.next(i)) {
        let c = value[i];
        if (!((c >= char'a' && c <= char'z') || isDigit(c) || c == char'_')) { return false; }
      }
      !commonWords.has(value)
    }

`ruleLetter` is a profile's letter in a check's rule.

    let ruleLetter(rule: String, dialect: Dialect): Int {
      let name = dialect.name;
      let place = if (name == "sqlite") {
        0
      } else if (name == "postgres") {
        1
      } else if (name == "mysql") {
        2
      } else if (name == "mysqlNoBackslashEscapes") {
        3
      } else {
        4
      };
      var i = String.begin;
      for (var k = 0; k < place && rule.hasIndex(i); k += 1) { i = rule.next(i); }
      if (rule.hasIndex(i)) { rule[i] } else { 0 }
    }

Precedence levels, from loosest to tightest.

    let levelOr = 1;
    let levelAnd = 2;
    let levelNot = 3;
    let levelPredicate = 4;
    let levelConcat = 5;
    let levelSum = 6;
    let levelProduct = 7;
    let levelUnary = 8;
    let levelPrimary = 9;
