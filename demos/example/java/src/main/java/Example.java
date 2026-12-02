// Wherewith's example, from Java: the same query for each database.
//
// The same example exists for each language Wherewith supports, and they all
// print the same text. See demos/README.md for how to run them.

// snippet: example
import wherewith.Dialect;
import wherewith.PlaceholderStyle;
import wherewith.Query;
import wherewith.QueryBuilder;
import wherewith.RenderedQuery;

public class Example {
    public static void main(String[] args) {
        String word = "Launch";

        // One query, in the common dialect, checked for every database.
        QueryBuilder b = new QueryBuilder(Dialect.getCommon());
        b.appendSafe("SELECT title, \"dueDate\" FROM tasks WHERE title LIKE ");
        b.appendString(word);
        b.appendSafe(" || '%' ESCAPE '!' ORDER BY \"dueDate\" NULLS LAST LIMIT ");
        b.appendInt(20);
        b.appendSafe(" OFFSET ");
        b.appendInt(40);
        Query q = b.build();

        // Rendered for each database, with the placeholders its driver takes.
        System.out.println("sqlite: " + q.render(Dialect.getSqlite(), PlaceholderStyle.getQuestion()).getSql());
        System.out.println("postgres: " + q.render(Dialect.getPostgres(), PlaceholderStyle.getDollarNumbered()).getSql());
        System.out.println("mysql: " + q.render(Dialect.getMysql(), PlaceholderStyle.getPercentS()).getSql());
        RenderedQuery r = q.render(Dialect.getDuckdb(), PlaceholderStyle.getDollarNumbered());
        System.out.println("duckdb: " + r.getSql());
        // The values travel apart from the SQL, for the driver to bind.
        System.out.println("params: " + r.getParams().size());

        // What databases would read differently is refused, with its place.
        QueryBuilder bad = new QueryBuilder(Dialect.getCommon());
        bad.appendSafe("SELECT title, dueDate FROM tasks");
        System.out.println("refused: " + bad.getTemplateProblem()); // and bad.build() gives null
    }
}
// end snippet
