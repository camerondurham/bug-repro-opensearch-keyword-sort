import com.sun.management.ThreadMXBean;
import java.lang.management.ManagementFactory;
import java.lang.reflect.Method;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.List;
import org.apache.lucene.document.Field;
import org.apache.lucene.document.SortedSetDocValuesField;
import org.apache.lucene.document.StringField;
import org.apache.lucene.index.*;
import org.apache.lucene.search.*;
import org.apache.lucene.search.comparators.TermOrdValComparator;
import org.apache.lucene.store.FSDirectory;
import org.apache.lucene.util.BytesRef;

/** One thread, one already-routed shard. No early termination by index sort. */
public final class Pages implements AutoCloseable {
  static final int K = 250;
  static final Sort SORT = new Sort(
      new SortedSetSortField("name", false, SortedSetSelector.Type.MIN),
      new SortedSetSortField("id", false, SortedSetSelector.Type.MIN));
  static final List<String> CASES = List.of("plain", "source", "ordered", "shuffled", "exact", "switch");
  static final ThreadMXBean CPU = ManagementFactory.getPlatformMXBean(ThreadMXBean.class);

  static void require(boolean condition, String message) {
    if (!condition) throw new AssertionError(message);
  }

  static void build(String name) throws Exception {
    var rows = Files.readAllLines(Path.of(name + ".tsv"));
    try (var dir = FSDirectory.open(Path.of(name));
         var writer = new IndexWriter(dir, new IndexWriterConfig()
             .setMergePolicy(NoMergePolicy.INSTANCE).setRAMBufferSizeMB(256))) {
      for (int i = 0; i < rows.size(); i++) {
        if (!name.equals("switch") && i == rows.size() / 2) writer.flush();
        var fields = rows.get(i).split("\t");
        var primary = new BytesRef(fields[1]);
        var secondary = new BytesRef(fields[2]);
        writer.addDocument(List.of(
            new StringField("filter", fields[0], Field.Store.NO),
            new StringField("name", primary, Field.Store.NO),
            name.equals("plain") ? new SortedSetDocValuesField("name", primary)
                                 : SortedSetDocValuesField.indexedField("name", primary),
            new StringField("id", secondary, Field.Store.NO),
            new SortedSetDocValuesField("id", secondary)));
      }
    }
  }

  record Expected(int doc, BytesRef name, BytesRef id) {}
  record Session(Query query, int matches, Expected[] expected) {}

  final String name;
  final FSDirectory dir;
  final DirectoryReader reader;
  final IndexSearcher searcher;
  final int pages, threshold;
  final Session[] sessions = new Session[4];
  final TopFieldDocs[] results;
  final String digest;
  long checked;

  Pages(String name) throws Exception {
    this.name = name;
    String shape = name.equals("exact") ? "shuffled" : name;
    boolean control = name.equals("switch");
    pages = control ? 1 : 3;
    threshold = name.equals("exact") ? 10000 : 1;
    results = new TopFieldDocs[pages * sessions.length];
    dir = FSDirectory.open(Path.of(shape));
    reader = DirectoryReader.open(dir);
    require(reader.maxDoc() == (control ? 49152 : 22929)
        && reader.leaves().size() == (control ? 1 : 2) && !reader.hasDeletions(), "layout");
    for (var leaf : reader.leaves()) {
      var lr = leaf.reader();
      require(lr.getMetaData().sort() == null && lr.terms("name").getDocCount() == lr.maxDoc()
          && (lr.getDocValuesSkipper("name") == null) == name.equals("plain"), "index mismatch");
    }
    searcher = new IndexSearcher(reader);
    searcher.setQueryCache(null);
    var oracle = Path.of(shape + ".expected");
    digest = HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(Files.readAllBytes(oracle)));
    var lines = Files.readAllLines(oracle).iterator();
    for (int i = 0; i < sessions.length; i++) {
      String[] header = lines.next().split("\t");
      Query q = new BooleanQuery.Builder()
          .add(new TermQuery(new Term("filter", header[0])), BooleanClause.Occur.FILTER).build();
      var expected = new Expected[K * pages];
      for (int j = 0; j < expected.length; j++) {
        String[] hit = lines.next().split("\t");
        expected[j] = new Expected(Integer.parseInt(hit[0]), new BytesRef(hit[1]), new BytesRef(hit[2]));
      }
      sessions[i] = new Session(q, Integer.parseInt(header[1]), expected);
    }
    require(!lines.hasNext(), "extra oracle row");
  }

  void collect() throws Exception {
    int n = 0;
    for (Session s : sessions) {
      FieldDoc after = null;
      for (int page = 0; page < pages; page++) {
        var hits = searcher.search(s.query, new TopFieldCollectorManager(SORT, K, after, threshold));
        results[n++] = hits;
        if (page + 1 < pages) {
          // OpenSearch passes only the sort values. The second keyword is unique.
          after = new FieldDoc(Integer.MAX_VALUE, 0f, ((FieldDoc) hits.scoreDocs[K - 1]).fields);
        }
      }
    }
  }

  void validate() {
    for (int p = 0; p < results.length; p++) {
      var session = sessions[p / pages];
      var hits = results[p];
      var total = hits.totalHits;
      require(hits.scoreDocs.length == K && total.value() >= K && total.value() <= session.matches
          && (total.relation() == TotalHits.Relation.EQUAL_TO ? total.value() == session.matches
              : threshold < session.matches), "count");
      for (int i = 0; i < K; i++) {
        var got = (FieldDoc) hits.scoreDocs[i];
        var want = session.expected[(p % pages) * K + i];
        require(got.doc == want.doc && want.name.equals(got.fields[0]) && want.id.equals(got.fields[1]),
            "ranked hit mismatch");
      }
      checked += K;
    }
  }

  void negativeControl() {
    var hit = results[0].scoreDocs[0];
    int saved = hit.doc;
    hit.doc = results[0].scoreDocs[1].doc;
    try {
      validate();
      throw new AssertionError("accepted wrong doc");
    } catch (AssertionError e) {
      if (!"ranked hit mismatch".equals(e.getMessage())) throw e;
    } finally {
      hit.doc = saved;
    }
  }

  @Override
  public void close() throws Exception {
    reader.close();
    dir.close();
  }

  static long gc(boolean count) {
    return ManagementFactory.getGarbageCollectorMXBeans().stream()
        .mapToLong(g -> count ? g.getCollectionCount() : g.getCollectionTime()).sum();
  }

  static void run(List<Pages> cases, int round, int warm, int batches) throws Exception {
    require(CPU.isThreadAllocatedMemoryEnabled() && CPU.isThreadCpuTimeEnabled(), "JVM counters");
    var jit = ManagementFactory.getCompilationMXBean();
    long[][] raw = new long[cases.size() * batches][3];
    long gcs = 0, gcTime = 0, compile = 0;
    for (int b = -warm; b < batches; b++) {
      if (b == 0) {
        gcs = gc(true);
        gcTime = gc(false);
        compile = jit.getTotalCompilationTime();
      }
      for (int i = 0; i < cases.size(); i++) {
        var c = cases.get(Math.floorMod(round - 1 + b + i, cases.size()));
        long allocated = CPU.getCurrentThreadAllocatedBytes();
        long cpu = CPU.getCurrentThreadCpuTime();
        long start = System.nanoTime();
        c.collect();
        long elapsed = System.nanoTime() - start;
        cpu = CPU.getCurrentThreadCpuTime() - cpu;
        allocated = CPU.getCurrentThreadAllocatedBytes() - allocated;
        c.validate();
        if (b >= 0) {
          long[] row = raw[b * cases.size() + i];
          row[0] = elapsed;
          row[1] = cpu;
          row[2] = allocated;
        }
      }
    }
    System.out.println("fork," + cases.stream().mapToLong(c -> c.checked).sum() + ","
        + (gc(true) - gcs) + "," + (gc(false) - gcTime) + "," + (jit.getTotalCompilationTime() - compile));
    for (int n = 0; n < raw.length; n++) {
      int batch = n / cases.size();
      var c = cases.get((round - 1 + batch + n) % cases.size());
      System.out.println(c.name + "," + batch + "," + raw[n][0] + "," + raw[n][1] + "," + raw[n][2]);
    }
  }

  public static void main(String[] args) throws Exception {
    if (args[0].equals("build")) {
      for (var name : CASES) if (!name.equals("exact")) build(name);
      return;
    }
    Class<?> clazz = TermOrdValComparator.class;
    var from = Path.of(clazz.getProtectionDomain().getCodeSource().getLocation().toURI());
    require(from.toRealPath().equals(Path.of(args[0]).toRealPath()), "wrong comparator");
    var state = Class.forName(clazz.getName() + "$PostingsBasedCompetitiveState");
    require(state.getProtectionDomain().getCodeSource().equals(clazz.getProtectionDomain().getCodeSource()),
        "shadowed postings implementation");
    try (var in = state.getResourceAsStream("TermOrdValComparator$PostingsBasedCompetitiveState.class")) {
      var hash = MessageDigest.getInstance("SHA-256").digest(in.readAllBytes());
      require(HexFormat.of().formatHex(hash).equals(System.getProperty("stateHash")), "bytecode drift");
    }
    Method probe = null;
    try {
      probe = clazz.getMethod("counts");
    } catch (NoSuchMethodException clean) {
      require(!clazz.desiredAssertionStatus(), "assertions enabled while timing");
    }
    require((probe != null) == args[1].equals("probe"), "instrumentation mismatch");
    IndexSearcher.setMaxClauseCount(1024);
    var cases = new ArrayList<Pages>();
    for (var name : CASES) cases.add(new Pages(name));
    if (probe != null) {
      for (var c : cases) {
        c.collect();
        c.validate();
        System.out.println(c.name + "," + probe.invoke(null) + "," + c.digest);
      }
    } else {
      run(cases, Integer.parseInt(args[1]), Integer.parseInt(args[2]), Integer.parseInt(args[3]));
    }
    for (var c : cases) {
      c.negativeControl();
      c.close();
    }
  }
}
