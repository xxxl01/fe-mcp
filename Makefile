CFLAGS ?= -O2
# macOS (Homebrew) 可能需要: make CPPFLAGS=-I$$(brew --prefix)/include LDFLAGS=-L$$(brew --prefix)/lib
gbaserv: gbaserv.c
	$(CC) $(CFLAGS) $(CPPFLAGS) $(LDFLAGS) -o $@ $< -lmgba
