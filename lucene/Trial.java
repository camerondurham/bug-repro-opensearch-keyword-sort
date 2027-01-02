import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;
import org.apache.lucene.document.*;
import org.apache.lucene.index.*;
import org.apache.lucene.search.*;
import org.apache.lucene.store.*;
import org.apache.lucene.util.*;

public class Trial {
  static final int K = 250;
  static final String KEY = "item_key";
  static final Query FILTER =
      new BooleanQuery.Builder()
          .add(new TermQuery(new Term("tenant_id", "tenant-a")), BooleanClause.Occur.FILTER)
          .build();
  static final Sort SORT =
      new Sort(
          new SortedSetSortField(KEY, false, SortedSetSelector.Type.MIN),
          new SortedNumericSortField("market_id", SortField.Type.LONG, false));

  static String key(int rank) {
    String s = Integer.toString(1_000_000_000 + rank);
    return "item-" + s.substring(1);
  }

  static int shard(String id) {
    // OpenSearch defaults for 18 primaries: 576 routing shards, 32 per primary.
    byte[] b = id.getBytes(StandardCharsets.UTF_16LE);
    return Math.floorMod(StringHelper.murmurhash3_x86_32(b, 0, b.length, 0), 576) / 32;
  }

  static void check(boolean ok) {
    if (!ok) throw new AssertionError("fixture or top-K mismatch");
  }

  static void build(Path root, String shape) throws Exception {
    boolean big = shape.equals("large"), dv = shape.startsWith("dv");
    int n = big ? 1_000_000 : 198_000, count = big ? 1 : 18;
    var rows = new ArrayList<ArrayList<Integer>>();
    int[] split = new int[count];
    for (int s = 0; s < count; ++s) rows.add(new ArrayList<>());
    for (int i = 0; i < n; ++i) {
      int rank = shape.equals("dvOrdered") ? i : (int) (104729L * i % n);
      int s = big ? 0 : shard(key(rank));
      rows.get(s).add(rank);
      // repro.py refreshes after 20 batches of 5,000, then after the final 98,000.
      if (i < 100_000) ++split[s];
    }
    for (int s = 0; s < count; ++s) {
      Path path = root.resolve(shape + s);
      var ranks = rows.get(s);
      int[] pos = new int[n];
      try (Directory dir = FSDirectory.open(path);
          IndexWriter w =
              new IndexWriter(
                  dir,
                  new IndexWriterConfig()
                      .setOpenMode(IndexWriterConfig.OpenMode.CREATE)
                      .setRAMBufferSizeMB(768)
                      .setMergePolicy(NoMergePolicy.INSTANCE))) {
        for (int i = 0; i < ranks.size(); ++i) {
          if (!big && i == split[s]) w.flush();
          int r = ranks.get(i);
          pos[r] = i;
          BytesRef id = new BytesRef(key(r));
          var doc = new Document();
          doc.add(new StringField("tenant_id", "tenant-a", Field.Store.NO));
          doc.add(new StringField(KEY, id, Field.Store.NO));
          doc.add(
              dv
                  ? SortedSetDocValuesField.indexedField(KEY, id)
                  : new SortedSetDocValuesField(KEY, id));
          doc.add(new SortedNumericDocValuesField("market_id", r % 16));
          w.addDocument(doc);
        }
      }
      // Independent expectation from input ranks and positions, without Lucene search.
      Collections.sort(ranks);
      try (var out =
          new DataOutputStream(Files.newOutputStream(root.resolve(shape + s + ".oracle")))) {
        out.writeInt(ranks.size());
        out.writeInt(big ? ranks.size() : split[s]);
        for (int i = 0; i < K; ++i) {
          int r = ranks.get(i);
          out.writeInt(r);
          out.writeInt(pos[r]);
        }
      }
      System.out.println(
          shape
              + ","
              + s
              + ","
              + ranks.size()
              + ","
              + (big ? ranks.size() : split[s])
              + ","
              + (big ? 0 : ranks.size() - split[s]));
    }
  }

  static void trial(Path root, String name, int warm, int reps) throws Exception {
    String shape = name.equals("late") ? "repro" : name;
    int threshold = name.equals("late") ? 10000 : 1;
    int count = shape.equals("large") ? 1 : 18;
    var searchers = new IndexSearcher[count];
    var dirs = new Directory[count];
    var docs = new TopFieldDocs[count];
    var expected = new BytesRef[count][K];
    var market = new long[count][K];
    var ids = new int[count][K];
    for (int s = 0; s < count; ++s) {
      dirs[s] = FSDirectory.open(root.resolve(shape + s));
      var reader = DirectoryReader.open(dirs[s]);
      check(reader.leaves().size() == (count == 1 ? 1 : 2) && !reader.hasDeletions());
      for (var leaf : reader.leaves()) {
        var lr = leaf.reader();
        check(lr.terms(KEY).size() == lr.maxDoc());
        check((lr.getDocValuesSkipper(KEY) != null) == shape.startsWith("dv"));
      }
      searchers[s] = new IndexSearcher(reader);
      searchers[s].setQueryCache(null);
      try (var in =
          new DataInputStream(Files.newInputStream(root.resolve(shape + s + ".oracle")))) {
        check(in.readInt() == reader.maxDoc());
        check(in.readInt() == reader.leaves().getFirst().reader().maxDoc());
        for (int i = 0; i < K; i++) {
          int r = in.readInt();
          expected[s][i] = new BytesRef(key(r));
          market[s][i] = r % 16;
          ids[s][i] = in.readInt();
        }
      }
    }
    long[] ns = new long[warm + reps];
    long previous = -1;
    for (int rep = 0; rep < ns.length; ++rep) {
      long start = System.nanoTime();
      for (int s = 0; s < count; ++s)
        docs[s] = searchers[s].search(FILTER, new TopFieldCollectorManager(SORT, K, threshold));
      ns[rep] = System.nanoTime() - start;
      long collected = 0;
      for (int s = 0; s < count; ++s) {
        check(docs[s].scoreDocs.length == K);
        collected += docs[s].totalHits.value();
        for (int i = 0; i < K; i++) {
          var d = (FieldDoc) docs[s].scoreDocs[i];
          check(
              d.doc == ids[s][i]
                  && expected[s][i].equals(d.fields[0])
                  && (Long) d.fields[1] == market[s][i]);
        }
      }
      check(previous < 0 || previous == collected);
      previous = collected;
    }
    for (int i = 0; i < ns.length; ++i)
      System.out.println(name + "," + (i - warm) + "," + ns[i] + "," + previous);
    for (int s = 0; s < count; ++s) {
      searchers[s].getIndexReader().close();
      dirs[s].close();
    }
  }

  public static void main(String[] args) throws Exception {
    Path root = Path.of(args[0]);
    if ("build".equals(args[1])) {
      for (String shape : List.of("repro", "dv", "dvOrdered", "large")) build(root, shape);
      return;
    }
    IndexSearcher.setMaxClauseCount(Integer.parseInt(args[1]));
    check(IndexSearcher.getMaxClauseCount() == Integer.parseInt(args[1]));
    for (String name : args[4].split(",")) {
      trial(root, name, Integer.parseInt(args[2]), Integer.parseInt(args[3]));
      if (Boolean.getBoolean("probe")) {
        var clazz = Class.forName("org.apache.lucene.search.comparators.TermOrdValComparator");
        System.out.println(name + "," + clazz.getMethod("report").invoke(null));
      }
    }
  }
}
