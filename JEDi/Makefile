CC ?= cc
CFLAGS ?= -Wall -Wextra -O2

TARGET = jedi
SRCS = jedi.c

.PHONY: all clean test

all: $(TARGET)

$(TARGET): $(SRCS)
	$(CC) $(CFLAGS) -o $@ $(SRCS)

test: $(TARGET)
	python3 test_jedi.py

clean:
	rm -f $(TARGET)
