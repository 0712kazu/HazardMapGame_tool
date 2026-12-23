#!/usr/bin/perl
use Text::ParseWords;

open(OLD,"lank_old.csv") || die "Can't open lank_old.csv\n";
open(NEW,"lank_new.csv") || die "Can't open lank_new.csv\n";
open(ADD,"> lank_add.csv") || die "Can't open lank_add.csv\n";
while(<OLD>){
	s/\s+$//;
	@fld=&parse_line(',',undef,$_);
	$new{$fld[0]}=1;
}
while(<NEW>){
	s/\s+$//;
	@fld=&parse_line(',',undef,$_);
	if($new{$fld[0]} != 1){
		print ADD "$_\n";
	}
}

close(OLD);
close(NEW);
