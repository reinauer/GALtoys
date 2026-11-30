/*
 * jedi.c - JED Interpreter: Convert non-standard JED files to standard JEDEC
 *
 * Supported input formats:
 *
 * Wellon programmer:
 *   - Header: "MODEL: Wellon"
 *   - Missing ETX (0x03) character
 *   - Missing file checksum after ETX
 *   - Token delimiter '*' after value (e.g., "QF0000*" vs "*QF0000")
 *   - Incorrect QF value (often 0)
 *
 * G540 programmer:
 *   - Header: "TITL:"
 *   - Missing STX/ETX
 *   - Token delimiter '*' after value
 *   - Single "L0000" followed by fuse data on separate lines
 *
 * Universal programmer:
 *   - Header: "Fuse map [produced by] universal [device] programmer"
 *   - Rewritten for GALEP, keeping the row layout
 *
 * Anything else (Galdurino, LabTool-48, paltogal, GALer, MACHXL, ...):
 *   - Read as generic JEDEC fields (QF, QP, F, L, NOTE)
 *   - The original header is kept as NOTE fields
 *
 * The device name comes from -d, the input header, or the fuse count (QF
 * values that only one GAL type uses). QP comes from the input, the device
 * or the fuse count, and is left out when none of them gives it.
 *
 * Output: Standard JEDEC format compatible with minipro
 */

#include <ctype.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>

#define STX 0x02
#define ETX 0x03
#define ROW_SIZE 32
#define MAX_FUSES 65536

typedef enum {
	FORMAT_UNKNOWN,
	FORMAT_WELLON,
	FORMAT_G540,
	FORMAT_UNIVERSAL,
	FORMAT_GALEP,
	FORMAT_STANDARD
} jed_format_t;

typedef struct {
	uint32_t addr;
	uint16_t len;
} fuse_row_t;

static const char *format_name(jed_format_t fmt)
{
	switch (fmt) {
	case FORMAT_WELLON:
		return "Wellon";
	case FORMAT_G540:
		return "G540";
	case FORMAT_UNIVERSAL:
		return "Universal Programmer";
	case FORMAT_GALEP:
		return "GALEP";
	case FORMAT_STANDARD:
		return "Standard JEDEC";
	default:
		return "Unknown";
	}
}

static int has_stx_prefix(const char *buffer, size_t size)
{
	size_t limit = size < 8 ? size : 8;

	return memchr(buffer, STX, limit) != NULL;
}

static jed_format_t detect_format(const char *buffer, size_t size)
{
	if (strstr(buffer, "MODEL: Wellon"))
		return FORMAT_WELLON;
	if (strstr(buffer, "TITL:"))
		return FORMAT_G540;
	if (strstr(buffer, "GALEP Jedec-File"))
		return FORMAT_GALEP;
	if (has_stx_prefix(buffer, size) &&
	    (strstr(buffer, "Fuse map produced by universal programmer") ||
	     strstr(buffer, "Fuse map produced by universal device programmer") ||
	     strstr(buffer, "Fuse map universal device programmer")))
		return FORMAT_UNIVERSAL;
	/* Check for standard format: STX present and *QF token */
	if (memchr(buffer, STX, size < 100 ? size : 100) && strstr(buffer, "*QF"))
		return FORMAT_STANDARD;
	return FORMAT_UNKNOWN;
}

static void usage(const char *prog)
{
	fprintf(stderr, "Usage: %s [-d device] <input.jed> [output.jed]\n", prog);
	fprintf(stderr, "\nJED Interpreter - Convert non-standard JED to JEDEC format\n");
	fprintf(stderr, "\nSupported formats: Wellon, G540, Universal Programmer,\n"
			"and generic JEDEC without STX/ETX or a device name\n");
	fprintf(stderr, "\n  -d device  Device name to write (e.g. GAL16V8, PAL20L8).\n"
			"             Without it the name comes from the input header,\n"
			"             or from the fuse count for GAL16V8/20V8/22V10/\n"
			"             20RA10/6001.\n");
	fprintf(stderr, "\nIf output is omitted, writes to <input>_fixed.jed\n");
}

/*
 * Parse fuse data for Wellon format:
 * L000000 11111111111111111111111111111111*
 * L000032 11111111111111111111111111111111*
 */
static uint32_t parse_wellon_fuses(const char *buffer, uint8_t *fuses,
				   uint32_t max_fuses)
{
	const char *p = buffer;
	uint32_t max_addr = 0;

	while ((p = strstr(p, "L")) != NULL) {
		uint32_t addr;
		char *data_start;

		/* Skip if not at token boundary */
		if (p > buffer && isalpha((unsigned char)*(p - 1))) {
			p++;
			continue;
		}

		addr = strtoul(p + 1, &data_start, 10);
		if (data_start == p + 1) {
			p++;
			continue;
		}

		while (*data_start && isspace((unsigned char)*data_start))
			data_start++;

		while (*data_start == '0' || *data_start == '1') {
			if (addr >= max_fuses)
				break;
			fuses[addr] = (*data_start == '1') ? 1 : 0;
			if (addr >= max_addr)
				max_addr = addr + 1;
			addr++;
			data_start++;
			while (*data_start &&
			       (isspace((unsigned char)*data_start) ||
			        iscntrl((unsigned char)*data_start)) &&
			       *data_start != '*')
				data_start++;
		}
		p = data_start;
	}
	return max_addr;
}

/*
 * Parse fuse data for G540 format:
 * L0000
 * 11111111111111111111111111111111111111111111
 * 11111111111111111111111111111111111111111111*
 */
static uint32_t parse_g540_fuses(const char *buffer, uint8_t *fuses,
				 uint32_t max_fuses)
{
	const char *p;
	uint32_t addr = 0;

	p = strstr(buffer, "L0");
	if (!p)
		p = strstr(buffer, "L");
	if (!p)
		return 0;

	/* Skip to end of L line */
	while (*p && *p != '\n' && *p != '\r')
		p++;

	while (*p) {
		while (*p && (isspace((unsigned char)*p) ||
		       iscntrl((unsigned char)*p)))
			p++;

		if (!*p || *p == 'C' || *p == '*')
			break;

		while (*p == '0' || *p == '1') {
			if (addr >= max_fuses)
				return addr;
			fuses[addr++] = (*p == '1') ? 1 : 0;
			p++;
		}

		if (*p == '*')
			break;
	}
	return addr;
}

static int append_fuse_row(fuse_row_t **rows, size_t *count, size_t *capacity,
			   uint32_t addr, uint16_t len)
{
	fuse_row_t *grown;
	size_t new_capacity;

	if (*count == *capacity) {
		new_capacity = *capacity ? (*capacity * 2) : 128;
		grown = realloc(*rows, new_capacity * sizeof(**rows));
		if (!grown)
			return -1;
		*rows = grown;
		*capacity = new_capacity;
	}

	(*rows)[*count].addr = addr;
	(*rows)[*count].len = len;
	(*count)++;
	return 0;
}

static int parse_line_records(const char *buffer, uint8_t *fuses,
			      uint32_t max_fuses, fuse_row_t **rows_out,
			      size_t *row_count_out, uint32_t *qf_out)
{
	const char *line = buffer;
	fuse_row_t *rows = NULL;
	size_t count = 0, capacity = 0;
	uint32_t max_addr = 0;

	while (*line) {
		const char *cursor = line;
		const char *line_end;
		char *addr_end;
		uint32_t addr, row_addr;
		uint16_t bits = 0;

		while (*cursor == STX || *cursor == '\r' || *cursor == '\n')
			cursor++;
		if (!*cursor || *cursor == ETX)
			break;

		line_end = cursor;
		while (*line_end && *line_end != '\r' && *line_end != '\n' &&
		       *line_end != ETX)
			line_end++;

		if (*cursor == '*')
			cursor++;
		if (*cursor == 'L') {
			addr = strtoul(cursor + 1, &addr_end, 10);
			if (addr_end != cursor + 1) {
				while (addr_end < line_end &&
				       isspace((unsigned char)*addr_end))
					addr_end++;

				row_addr = addr;
				while (addr_end < line_end && *addr_end != '*') {
					if (*addr_end == '0' || *addr_end == '1') {
						if (addr >= max_fuses)
							break;
						fuses[addr++] = (*addr_end == '1') ? 1 : 0;
						bits++;
					}
					addr_end++;
				}

				if (bits > 0) {
					if (append_fuse_row(&rows, &count, &capacity,
							    row_addr, bits) < 0) {
						free(rows);
						return -1;
					}
					if (addr > max_addr)
						max_addr = addr;
				}
			}
		}

		line = line_end;
		while (*line == '\r' || *line == '\n')
			line++;
	}

	*rows_out = rows;
	*row_count_out = count;
	*qf_out = max_addr;
	return 0;
}

static int extract_stx_header_line(const char *buffer, char *name, size_t size)
{
	const char *p = strchr(buffer, STX);
	const char *end;
	size_t len;

	if (!p)
		return -1;

	p++;
	while (*p == '\r' || *p == '\n')
		p++;
	if (!*p)
		return -1;

	end = p;
	while (*end && *end != '\r' && *end != '\n' && *end != ETX)
		end++;

	len = end - p;
	if (len >= size)
		len = size - 1;
	if (len > 0)
		memcpy(name, p, len);
	name[len] = '\0';

	while (len > 0 && isspace((unsigned char)name[len - 1]))
		name[--len] = '\0';

	return 0;
}

static int extract_device_name(const char *buffer, char *name, size_t size,
			       jed_format_t format)
{
	const char *p = NULL, *end;
	size_t len;

	if (format == FORMAT_WELLON) {
		p = strstr(buffer, "TYPE:");
		if (p)
			p += 5;
	} else if (format == FORMAT_G540) {
		p = strstr(buffer, "TITL:");
		if (p)
			p += 5;
	} else if (format == FORMAT_UNIVERSAL || format == FORMAT_GALEP) {
		return extract_stx_header_line(buffer, name, size);
	}

	if (!p)
		return -1;

	while (*p && (*p == '\t' || *p == ' '))
		p++;

	end = strpbrk(p, "\r\n*");
	if (!end)
		return -1;

	len = end - p;
	if (len >= size)
		len = size - 1;
	strncpy(name, p, len);
	name[len] = '\0';

	while (len > 0 && isspace((unsigned char)name[len - 1]))
		name[--len] = '\0';

	return 0;
}

static uint32_t extract_qp(const char *buffer)
{
	const char *p = strstr(buffer, "QP");
	if (p)
		return strtoul(p + 2, NULL, 10);
	return 0;
}

/* Case-insensitive strstr. */
static const char *find_nocase(const char *haystack, const char *needle)
{
	size_t n = strlen(needle);

	for (; *haystack; haystack++)
		if (!strncasecmp(haystack, needle, n))
			return haystack;
	return NULL;
}

/*
 * GAL types whose fuse count no other supported device shares. ATF and
 * PALCE parts with the same count use the same layout.
 */
static const char *device_from_qf(uint32_t qf)
{
	switch (qf) {
	case 2194:
		return "GAL16V8";
	case 2706:
		return "GAL20V8";
	case 5892:
		return "GAL22V10";
	case 3274:
		return "GAL20RA10";
	case 8294:
		return "GAL6001";
	default:
		return NULL;
	}
}

/* Package pin count for a fuse count, or 0 if unknown. */
static uint32_t pins_from_qf(uint32_t qf)
{
	switch (qf) {
	case 2048: /* PAL16L8/16R4/16R6/16R8 */
	case 2194: /* GAL16V8 */
		return 20;
	case 2560: /* PAL20L8/20R4/20R6/20R8 */
	case 2706: /* GAL20V8 */
	case 3274: /* GAL20RA10 */
	case 5828: /* PAL22V10 */
	case 5892: /* GAL22V10 */
	case 8294: /* GAL6001 */
		return 24;
	default:
		return 0;
	}
}

/* Package pin count from a device name, then the fuse count; 0 if unknown. */
static uint32_t infer_qp(const char *device_name, uint32_t qf)
{
	static const char *const pins24[] = {
		"22V10", "20V8", "20RA10", "6001", "20L", "20R", "20X", "20P",
	};
	static const char *const pins20[] = {
		"16V8", "16L", "16R", "16P",
	};
	size_t i;

	for (i = 0; i < sizeof(pins24) / sizeof(pins24[0]); i++)
		if (find_nocase(device_name, pins24[i]))
			return 24;
	for (i = 0; i < sizeof(pins20) / sizeof(pins20[0]); i++)
		if (find_nocase(device_name, pins20[i]))
			return 20;
	return pins_from_qf(qf);
}

/*
 * Device named on a "Device" line of the header (the text before the first
 * '*'), as written by GALer ("Device: GAL20V8"), paltogal ("Device G16V8 ...")
 * or CUPL ("Device  g16v8a  Library ...").
 */
static int extract_header_device(const char *buffer, char *name, size_t size)
{
	const char *end = strchr(buffer, '*');
	const char *p;

	if (!end)
		end = buffer + strlen(buffer);
	for (p = buffer; p + 6 < end; p++) {
		const char *q;
		size_t len;

		if (strncasecmp(p, "Device", 6) ||
		    (p > buffer && isalnum((unsigned char)p[-1])))
			continue;
		q = p + 6;
		if (*q != ':' && *q != ' ' && *q != '\t')
			continue;
		while (q < end && (*q == ':' || *q == ' ' || *q == '\t'))
			q++;
		p = q;
		while (q < end && (isalnum((unsigned char)*q) || *q == '_' ||
				   *q == '-'))
			q++;
		if (q == p)
			continue;
		len = q - p;
		if (len >= size)
			len = size - 1;
		memcpy(name, p, len);
		name[len] = '\0';
		return 0;
	}

	/* A header line that is only a part name, as EQN2JED writes it. */
	for (p = buffer; p < end;) {
		static const char *const families[] = { "GAL", "PAL", "ATF", "PEEL" };
		const char *a = p, *b, *q;
		int digit = 0, family = 0;
		size_t i, len;

		while (p < end && *p != '\r' && *p != '\n')
			p++;
		b = p;
		while (p < end && (*p == '\r' || *p == '\n'))
			p++;
		while (a < b && !isalnum((unsigned char)*a))
			a++;
		while (b > a && isspace((unsigned char)b[-1]))
			b--;
		for (i = 0; i < sizeof(families) / sizeof(families[0]); i++)
			if (!strncasecmp(a, families[i], strlen(families[i])))
				family = 1;
		if (!family)
			continue;
		for (q = a; q < b; q++) {
			if (!isalnum((unsigned char)*q) && *q != '-' && *q != '/')
				break;
			digit |= isdigit((unsigned char)*q) != 0;
		}
		if (q != b || !digit)
			continue;
		len = b - a;
		if (len >= size)
			len = size - 1;
		memcpy(name, a, len);
		name[len] = '\0';
		return 0;
	}
	return -1;
}

/*
 * Choose the device name to write. -d wins. Otherwise a header name is kept
 * when it agrees with a fuse count that identifies a GAL, and replaced by the
 * GAL name when it does not (e.g. paltogal's "G16V8", or "PAL16L8" on a
 * 2194-fuse map). NOTE is set to explain a name that was not in the input.
 */
static void choose_device(char *name, size_t size, int have_name,
			  const char *forced, uint32_t qf, char *note,
			  size_t note_size)
{
	const char *gal = device_from_qf(qf);

	note[0] = '\0';
	if (forced) {
		if (gal && !find_nocase(forced, gal + 3))
			fprintf(stderr, "Warning: %u fuses is a %s, not %s\n", qf,
				gal, forced);
		snprintf(name, size, "%s", forced);
		snprintf(note, note_size, "Device name given on the JEDi command line");
		return;
	}
	if (gal) {
		if (have_name && find_nocase(name, gal + 3) &&
		    (!strncasecmp(name, "GAL", 3) ||
		     !strncasecmp(name, "PALCE", 5) ||
		     !strncasecmp(name, "ATF", 3)))
			return;
		if (have_name)
			snprintf(note, note_size,
				 "Device %s from QF%u; the input header says %s",
				 gal, qf, name);
		else
			snprintf(note, note_size,
				 "Device %s inferred from QF%u", gal, qf);
		snprintf(name, size, "%s", gal);
		return;
	}
	if (!have_name)
		name[0] = '\0';
}

/* Growable output buffer. */
typedef struct {
	char *data;
	size_t len, cap;
	int failed;
} outbuf_t;

static int ob_reserve(outbuf_t *ob, size_t extra)
{
	char *grown;
	size_t cap = ob->cap ? ob->cap : 4096;

	while (cap - ob->len <= extra)
		cap *= 2;
	if (cap == ob->cap)
		return 0;
	grown = realloc(ob->data, cap);
	if (!grown) {
		ob->failed = 1;
		return -1;
	}
	ob->data = grown;
	ob->cap = cap;
	return 0;
}

static int ob_printf(outbuf_t *ob, const char *fmt, ...)
{
	va_list ap;
	int n;

	va_start(ap, fmt);
	n = vsnprintf(NULL, 0, fmt, ap);
	va_end(ap);
	if (n < 0) {
		ob->failed = 1;
		return -1;
	}
	if (ob_reserve(ob, (size_t)n + 1) < 0)
		return -1;
	va_start(ap, fmt);
	vsnprintf(ob->data + ob->len, ob->cap - ob->len, fmt, ap);
	va_end(ap);
	ob->len += n;
	return 0;
}

static int ob_putc(outbuf_t *ob, char c)
{
	if (ob_reserve(ob, 2) < 0)
		return -1;
	ob->data[ob->len++] = c;
	ob->data[ob->len] = '\0';
	return 0;
}

/*
 * Append the input header (the text before the first '*') as NOTE fields,
 * one per non-empty line. Control characters become spaces.
 */
static int write_header_notes(outbuf_t *ob, const char *buffer)
{
	const char *p = buffer, *end = strchr(buffer, '*');

	if (!end)
		return 0;
	while (p < end) {
		const char *line_end = p, *a, *b;

		while (line_end < end && *line_end != '\r' && *line_end != '\n')
			line_end++;
		a = p;
		b = line_end;
		while (a < b && (isspace((unsigned char)*a) ||
				 iscntrl((unsigned char)*a)))
			a++;
		while (b > a && (isspace((unsigned char)b[-1]) ||
				 iscntrl((unsigned char)b[-1])))
			b--;
		if (b > a) {
			if (ob_printf(ob, "*NOTE Original header: ") < 0)
				return -1;
			for (; a < b; a++)
				if (ob_putc(ob, iscntrl((unsigned char)*a) ?
						' ' : *a) < 0)
					return -1;
			if (ob_printf(ob, "\r\n") < 0)
				return -1;
		}
		p = line_end;
		while (p < end && (*p == '\r' || *p == '\n'))
			p++;
	}
	return 0;
}

/* Step to the next '*'-delimited field after the header. */
static int next_field(const char **cursor, const char **start,
		      const char **end)
{
	const char *p = *cursor;

	if (!p || !*p || *p == ETX)
		return 0;
	while (*p && *p != ETX && (isspace((unsigned char)*p) ||
				   iscntrl((unsigned char)*p)))
		p++;
	*start = p;
	while (*p && *p != '*' && *p != ETX)
		p++;
	*end = p;
	*cursor = (*p == '*') ? p + 1 : p;
	return 1;
}

/*
 * Read generic JEDEC fields: QF, F (default fuse state), L (fuse rows) and
 * N (notes, collected for output). Returns the fuse count: QF when given and
 * large enough, otherwise one past the highest fuse set, or 0 if there were
 * no fields. NOTES receives the N fields, '*'-prefixed and CRLF-terminated.
 */
static uint32_t parse_jedec_fields(const char *buffer, uint8_t *fuses,
				   uint32_t max_fuses, outbuf_t *notes)
{
	const char *start = strchr(buffer, '*'), *cursor, *a, *b;
	uint32_t qf = 0, max_addr = 0;
	int fdefault = 0;

	if (!start)
		return 0;

	/* QF and F come before the fuse rows they apply to. */
	for (cursor = start + 1; next_field(&cursor, &a, &b);) {
		if (b - a > 2 && a[0] == 'Q' && a[1] == 'F' &&
		    isdigit((unsigned char)a[2]))
			qf = strtoul(a + 2, NULL, 10);
		else if (b - a >= 2 && a[0] == 'F' && isdigit((unsigned char)a[1]))
			fdefault = a[1] != '0';
	}
	if (qf > max_fuses)
		qf = max_fuses;
	memset(fuses, fdefault, qf);

	for (cursor = start + 1; next_field(&cursor, &a, &b);) {
		if (a < b && a[0] == 'N') {
			const char *e = b;

			while (e > a && isspace((unsigned char)e[-1]))
				e--;
			if (ob_printf(notes, "*%.*s\r\n", (int)(e - a), a) < 0)
				return 0;
		} else if (b - a > 1 && a[0] == 'L' &&
			   isdigit((unsigned char)a[1])) {
			char *p;
			uint32_t addr = strtoul(a + 1, &p, 10);

			for (; p < b; p++) {
				if (*p != '0' && *p != '1')
					continue;
				if (addr >= max_fuses)
					break;
				fuses[addr] = *p == '1';
				if (++addr > max_addr)
					max_addr = addr;
			}
		}
	}
	return qf >= max_addr ? qf : max_addr;
}

int main(int argc, char *argv[])
{
	FILE *fout;
	FILE *fin;
	char *buffer, *p;
	long file_size;
	uint8_t *fuses;
	uint32_t qf = 0, qp;
	uint16_t fuse_checksum = 0, file_checksum = 0;
	size_t i;
	char device_name[64] = "";
	char device_note[160] = "";
	char original_device[64] = "";
	const char *forced_device = NULL;
	const char *in_filename;
	int have_name, argi = 1;
	outbuf_t out = { 0 }, notes = { 0 };
	char out_filename[256];
	jed_format_t format;
	fuse_row_t *rows = NULL;
	size_t row_count = 0;

	while (argi < argc && argv[argi][0] == '-' && argv[argi][1]) {
		if (!strcmp(argv[argi], "-d") && argi + 1 < argc) {
			forced_device = argv[argi + 1];
			argi += 2;
		} else if (!strncmp(argv[argi], "-d", 2) && argv[argi][2]) {
			forced_device = argv[argi] + 2;
			argi++;
		} else {
			usage(argv[0]);
			return 1;
		}
	}
	if (argc - argi < 1 || argc - argi > 2) {
		usage(argv[0]);
		return 1;
	}
	in_filename = argv[argi];

	if (argc - argi == 2) {
		strncpy(out_filename, argv[argi + 1], sizeof(out_filename) - 1);
		out_filename[sizeof(out_filename) - 1] = '\0';
	} else {
		strncpy(out_filename, in_filename, sizeof(out_filename) - 12);
		out_filename[sizeof(out_filename) - 12] = '\0';
		p = strrchr(out_filename, '.');
		if (p)
			*p = '\0';
		strcat(out_filename, "_fixed.jed");
	}

	fin = fopen(in_filename, "rb");
	if (!fin) {
		fprintf(stderr, "Cannot open: %s\n", in_filename);
		return 1;
	}

	fseek(fin, 0, SEEK_END);
	file_size = ftell(fin);
	fseek(fin, 0, SEEK_SET);

	buffer = calloc(1, file_size + 1);
	if (!buffer) {
		fprintf(stderr, "Out of memory\n");
		fclose(fin);
		return 1;
	}
	if (fread(buffer, 1, file_size, fin) != (size_t)file_size) {
		fprintf(stderr, "Failed to read input file\n");
		free(buffer);
		fclose(fin);
		return 1;
	}
	fclose(fin);

	format = detect_format(buffer, file_size);
	printf("Format: %s\n", format_name(format));

	if (format == FORMAT_STANDARD || format == FORMAT_GALEP) {
		printf("File is already %s format\n",
		       format == FORMAT_GALEP ? "GALEP-compatible JEDEC" :
						"standard JEDEC");
		if (forced_device)
			printf("Ignoring -d %s; the file is not rewritten\n",
			       forced_device);
		free(buffer);
		return 0;
	}

	fuses = calloc(1, MAX_FUSES);
	if (!fuses) {
		fprintf(stderr, "Out of memory\n");
		free(buffer);
		return 1;
	}

	if (format == FORMAT_UNKNOWN)
		have_name = extract_header_device(buffer, device_name,
						  sizeof(device_name)) == 0;
	else
		have_name = extract_device_name(buffer, device_name,
						sizeof(device_name), format) == 0;

	switch (format) {
	case FORMAT_UNIVERSAL:
		if (parse_line_records(buffer, fuses, MAX_FUSES, &rows, &row_count,
				       &qf) < 0) {
			fprintf(stderr, "Out of memory\n");
			free(fuses);
			free(buffer);
			return 1;
		}
		break;
	case FORMAT_G540:
		qf = parse_g540_fuses(buffer, fuses, MAX_FUSES);
		break;
	case FORMAT_UNKNOWN:
		qf = parse_jedec_fields(buffer, fuses, MAX_FUSES, &notes);
		if (qf)
			break;
		/* No '*'-delimited fields: try the line-oriented readers. */
		/* fall through */
	default:
		qf = parse_wellon_fuses(buffer, fuses, MAX_FUSES);
		if (qf == 0)
			qf = parse_g540_fuses(buffer, fuses, MAX_FUSES);
		break;
	}

	if (qf == 0) {
		fprintf(stderr, "No fuse data found\n");
		free(rows);
		free(notes.data);
		free(fuses);
		free(buffer);
		return 1;
	}

	/*
	 * The universal programmer's first header line names the part. It is
	 * replaced only by -d or when the fuse count contradicts it, and is
	 * then kept as a further header line.
	 */
	snprintf(original_device, sizeof(original_device), "%s",
		 have_name ? device_name : "");
	choose_device(device_name, sizeof(device_name), have_name,
		      forced_device, qf, device_note, sizeof(device_note));
	if (device_name[0])
		printf("Device: %s\n", device_name);
	else
		fprintf(stderr, "Warning: device unknown; use -d to name it\n");
	if (device_note[0])
		printf("Note: %s\n", device_note);

	qp = extract_qp(buffer);
	if (!qp)
		qp = infer_qp(device_name, qf);
	if (qp)
		printf("Pins: %u\n", qp);

	printf("Fuses: %u\n", qf);

	for (i = 0; i < qf; i++)
		if (fuses[i])
			fuse_checksum += (0x01 << (i & 0x07));
	printf("Checksum: %04X\n", fuse_checksum);

	if (format == FORMAT_UNIVERSAL) {
		/*
		 * Lay the header out like a GALEP export: a banner line, the
		 * device on the second line, and '*' before QF. Without the
		 * '*' QF is read as part of the header, and a header starting
		 * with e.g. "16L8" reads as an L field to minipro.
		 */
		ob_printf(&out, "%c\r\nJEDi conversion of a universal programmer fuse map\r\n%s",
			  STX, device_name);
		if (original_device[0] && strcmp(original_device, device_name))
			ob_printf(&out, "\r\nOriginal device line: %s", original_device);
		ob_printf(&out, "*\r\n\r\nQF%u*\r\nF0*\r\nG0*\r\n\r\n", qf);
		for (i = 0; i < row_count; i++) {
			uint32_t addr = rows[i].addr;
			uint16_t len = rows[i].len;
			uint16_t j;

			ob_printf(&out, "L%05u ", addr);
			for (j = 0; j < len; j++)
				ob_putc(&out, fuses[addr + j] ? '1' : '0');
			ob_printf(&out, "*\r\n");
		}
		ob_printf(&out, "C%04X*\r\n%c", fuse_checksum, ETX);
	} else {
		ob_putc(&out, STX);
		ob_printf(&out, "\r\n");
		if (device_name[0])
			ob_printf(&out, "Device: %s\r\n\r\n", device_name);
		if (format == FORMAT_UNKNOWN)
			ob_printf(&out, "NOTE: Converted from an unrecognized format by JEDi\r\n\r\n");
		else
			ob_printf(&out, "NOTE: Converted from %s format by JEDi\r\n\r\n",
				  format_name(format));
		if (device_note[0])
			ob_printf(&out, "*NOTE %s\r\n", device_note);
		write_header_notes(&out, buffer);
		if (notes.len)
			ob_printf(&out, "%s", notes.data);
		if (qp)
			ob_printf(&out, "*QP%u\r\n", qp);
		ob_printf(&out, "*QF%u\r\n*F0\r\n*G0\r\n\r\n", qf);

		for (i = 0; i < qf; i++) {
			if ((i % ROW_SIZE) == 0)
				ob_printf(&out, "%s*L%05u ", i ? "\r\n" : "",
					  (uint32_t)i);
			ob_putc(&out, fuses[i] ? '1' : '0');
		}

		/*
		 * Terminate the final C field before ETX; strict parsers reject
		 * it otherwise.
		 */
		ob_printf(&out, "\r\n*C%04X\r\n*%c", fuse_checksum, ETX);
	}

	if (!out.data || out.failed || notes.failed) {
		fprintf(stderr, "Out of memory\n");
		free(out.data);
		free(rows);
		free(notes.data);
		free(fuses);
		free(buffer);
		return 1;
	}

	for (i = 0; i < out.len; i++)
		file_checksum += (uint8_t)out.data[i];

	if (ob_printf(&out, "%04X\r\n", file_checksum) < 0 || out.failed) {
		fprintf(stderr, "Out of memory\n");
		free(out.data);
		free(rows);
		free(notes.data);
		free(fuses);
		free(buffer);
		return 1;
	}

	fout = fopen(out_filename, "wb");
	if (!fout) {
		fprintf(stderr, "Cannot create: %s\n", out_filename);
		free(out.data);
		free(rows);
		free(notes.data);
		free(fuses);
		free(buffer);
		return 1;
	}
	fwrite(out.data, 1, out.len, fout);
	fclose(fout);

	printf("Wrote: %s\n", out_filename);

	free(out.data);
	free(rows);
	free(notes.data);
	free(fuses);
	free(buffer);
	return 0;
}
